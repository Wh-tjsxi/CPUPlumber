"""Does the queue stay right when agents and its own processes are killed at random?

Starts many small jobs with `cpuplumber run --ticket` and does one thing to each:

  leave        nothing: the result must be right
  kill-agent   kill -9 on the agent's command: the job must still finish, once
  kill-keeper  kill -9 on the process that keeps the job: it must be reported lost,
               unless it had already ended
  cancel       cpuplumber cancel: it must end, unless it had already ended

Afterwards no job may be live, no process may be left, and no job may have run
twice.

  python3 bench/soak.py --jobs 60 --seed 1

Uses a temporary state folder and never touches your own queue. Standard library
only. The exit code is 1 when anything was wrong.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import random
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent / "src"
ACTIONS = ("leave", "kill-agent", "kill-keeper", "cancel")
PATIENCE_S = 180
LOST = CANCELLED = 125
CONFIG = """
[machine]
cpu_idle_floor_pct = 0
memory_free_floor_pct = 0
max_swap_out_mb_per_s = 1000000
max_jobs = {together}
[queue]
kill_grace_s = 1
[defaults]
memory_mb = 1
cpu = 0
"""


class Soak:
    def __init__(self, folder: Path, together: int) -> None:
        self.folder = folder
        (folder / "config.toml").write_text(CONFIG.format(together=together))
        self.environment = {
            **{k: v for k, v in os.environ.items() if not k.startswith("CPUPLUMBER_")},
            "PYTHONPATH": str(SOURCE),
            "CPUPLUMBER_CONFIG": str(folder / "config.toml"),
            "CPUPLUMBER_STATE_DIR": str(folder / "state"),
        }

    def command(self, *arguments: str) -> list[str]:
        return [sys.executable, "-m", "cpuplumber", *arguments]

    def call(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            self.command(*arguments), env=self.environment, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=PATIENCE_S,
        )

    def leader(self, job: str) -> int | None:
        connection = sqlite3.connect(self.folder / "state" / "queue.sqlite3", timeout=PATIENCE_S)
        try:
            row = connection.execute("SELECT leader FROM jobs WHERE id = ?", (job,)).fetchone()
        finally:
            connection.close()
        return row[0] if row else None

    def one(self, index: int, action: str, code: int, work_s: float, after_s: float) -> dict:
        ran = self.folder / f"ran-{index}"
        script = f"echo x >> {ran}; sleep {work_s}; echo answer-{index}; exit {code}"
        front = subprocess.Popen(
            self.command("run", "--ticket", "--wait-for", str(PATIENCE_S), "--", "sh", "-c", script),
            env=self.environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, start_new_session=True,
        )
        said = front.stderr.readline()
        found = re.search(r"cpuplumber wait (\d+)", said)
        if not found:
            front.kill()
            return {"index": index, "action": action, "problem": f"no ticket: {said!r}"}
        ticket = found[1]
        time.sleep(after_s)
        if action == "kill-agent":
            try:
                os.killpg(front.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        elif action == "kill-keeper":
            self.kill_keeper(ticket)
        elif action == "cancel":
            self.call("cancel", ticket)
        result = self.call("wait", ticket, "--wait-for", str(PATIENCE_S))
        front.communicate(timeout=PATIENCE_S)
        runs = len(ran.read_text().splitlines()) if ran.exists() else 0
        finished = result.returncode == code and f"answer-{index}\n" in result.stdout and runs == 1
        stopped = result.returncode in (LOST, CANCELLED) and runs <= 1
        right = finished or (stopped and action in ("kill-keeper", "cancel"))
        return {
            "index": index, "action": action, "ticket": int(ticket), "expected": code,
            "code": result.returncode, "runs": runs,
            "problem": "" if right else f"{result.stdout!r} {result.stderr!r}",
        }

    def kill_keeper(self, ticket: str) -> None:
        leader = self.leader(ticket)
        if not leader:
            return
        parent = subprocess.run(
            ["ps", "-o", "ppid=", "-p", str(leader)], capture_output=True, text=True
        ).stdout.strip()
        if parent and int(parent) > 1:
            try:
                os.kill(int(parent), signal.SIGKILL)
            except ProcessLookupError:
                pass

    def left_over(self) -> list[str]:
        shown = subprocess.run(["ps", "-Ao", "pid=,command="], capture_output=True, text=True).stdout
        return [line for line in shown.splitlines() if str(self.folder) in line]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--jobs", type=int, default=60)
    parser.add_argument("--agents", type=int, default=12)
    parser.add_argument("--together", type=int, default=6)
    parser.add_argument("--seed", type=int, default=1)
    options = parser.parse_args()
    chance = random.Random(options.seed)
    began = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="cpuplumber-soak-") as holder:
        soak = Soak(Path(holder), options.together)
        plans = [
            (index, chance.choice(ACTIONS), chance.choice((0, 0, 3)),
             round(chance.uniform(0.1, 1.5), 2), round(chance.uniform(0, 2), 2))
            for index in range(options.jobs)
        ]
        with ThreadPoolExecutor(options.agents) as agents:
            results = list(agents.map(lambda plan: soak.one(*plan), plans))
        status = soak.call("status", "--json")
        broken = status.stderr.strip() if status.returncode else ""
        live = [] if broken else json.loads(status.stdout)["jobs"]
        time.sleep(1)
        left = soak.left_over()
    wrong = [result for result in results if result["problem"]]
    for result in wrong[:5]:
        print("WRONG", json.dumps(result))
    for (action, code), count in sorted(
        collections.Counter((r["action"], r.get("code")) for r in results).items(), key=str
    ):
        print(f"{action:<12} exit {code}: {count}")
    if broken:
        print(f"BROKEN status: {broken}")
    print(f"live jobs left: {len(live)}, processes left: {len(left)}")
    for line in left:
        print("LEFT", line[:200])
    print(f"seed {options.seed}: {len(results) - len(wrong)} of {len(results)} right "
          f"in {time.monotonic() - began:.0f} s")
    return int(bool(wrong or broken or live or left))


if __name__ == "__main__":
    sys.exit(main())
