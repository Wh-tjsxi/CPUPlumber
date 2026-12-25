"""What happens to jobs when they need more memory together than the machine has?

Starts JOBS jobs that each fill SHARE percent of the memory and hold it. Ways:

  direct        everything starts at once
  sized         through `cpuplumber run`, with the true size of each job
  undersized    through `cpuplumber run --restartable`, with a tenth of the true
                size, so the queue starts too many and has to correct itself

A job is right when it held all its memory and ended with code 0. The kernel is
asked to end these jobs first when memory runs out, never the rest of the system.

  python3 bench/memory.py --throwaway-machine --out results.json

This really runs out of memory. Use it only on a machine you can lose, such as a
CI runner. Linux only. Uses a temporary state folder and no config file. Standard
library only. The exit code is 1 when a `sized` job was not right.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent / "src"
WAYS = "direct,sized,undersized"
MB = 1024 * 1024
STEP_MB = 64
LONGEST_WAY_S = 240


def facts(name: str) -> dict[str, int]:
    lines = Path("/proc", name).read_text().splitlines()
    pairs = [line.replace(":", " ").split()[:2] for line in lines]
    return {pair[0]: int(pair[1]) for pair in pairs}


def fill(size_mb: int, grow_s: float, hold_s: float) -> None:
    Path("/proc/self/oom_score_adj").write_text("1000")
    block = os.urandom(MB)
    steps = size_mb // STEP_MB
    held = []
    for _ in range(steps):
        held.append(bytearray(block * STEP_MB))
        time.sleep(grow_s / steps)
    until = time.monotonic() + hold_s
    while time.monotonic() < until:
        for piece in held:
            piece[::4096] = bytes(len(piece[::4096]))
        time.sleep(0.2)
    print("held", len(held) * STEP_MB, flush=True)


def one_way(way: str, size_mb: int, options: argparse.Namespace) -> dict[str, object]:
    with tempfile.TemporaryDirectory() as folder:
        state = Path(folder)
        environment = {
            **os.environ,
            "PYTHONPATH": str(SOURCE),
            "CPUPLUMBER_STATE_DIR": folder,
            "CPUPLUMBER_CONFIG": str(state / "none.toml"),
        }
        job = [sys.executable, __file__, "fill", str(size_mb), str(options.grow_s), str(options.hold_s)]
        front = [sys.executable, "-m", "cpuplumber", "run", "--cpu", "0.5"]
        if way == "sized":
            job = [*front, "--memory", f"{size_mb}M", "--", *job]
        elif way == "undersized":
            job = [*front, "--memory", f"{size_mb // 10}M", "--restartable", "--", *job]
        killed_before = facts("vmstat")["oom_kill"]
        began = time.monotonic()
        processes = []
        for index in range(options.jobs):
            with open(state / f"output-{index}", "w") as output:
                processes.append(
                    subprocess.Popen(
                        job, env=environment, stdin=subprocess.DEVNULL, stdout=output,
                        stderr=subprocess.STDOUT, start_new_session=True,
                    )
                )
        least_free = 100.0
        most_swap_mb = 0
        most_together = 0
        while any(process.poll() is None for process in processes):
            now = facts("meminfo")
            least_free = min(least_free, now["MemAvailable"] * 100 / now["MemTotal"])
            most_swap_mb = max(most_swap_mb, (now["SwapTotal"] - now["SwapFree"]) // 1024)
            shown = subprocess.run(["pgrep", "-fc", "memory.py fill"], capture_output=True, text=True)
            most_together = max(most_together, int(shown.stdout or 0))
            if time.monotonic() - began > LONGEST_WAY_S:
                for process in processes:
                    if process.poll() is None:
                        os.killpg(process.pid, signal.SIGTERM)
                break
            time.sleep(0.25)
        exits = [process.wait() for process in processes]
        outputs = [(state / f"output-{index}").read_text() for index in range(options.jobs)]
        right = sum(code == 0 and "held" in text for code, text in zip(exits, outputs, strict=True))
        return {
            "way": way,
            "right": right,
            "jobs": options.jobs,
            "exits": exits,
            "ended_by_kernel": facts("vmstat")["oom_kill"] - killed_before,
            "seconds": round(time.monotonic() - began, 1),
            "least_free_pct": round(least_free, 1),
            "most_swap_mb": most_swap_mb,
            "most_processes_at_once": most_together,
            "said": sorted({
                line for text in outputs for line in text.splitlines()
                if line.startswith("cpuplumber:") and " started: " not in line
            }),
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--throwaway-machine", action="store_true")
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--share", type=int, default=28, help="percent of memory for each job")
    parser.add_argument("--grow-s", type=float, default=4.0)
    parser.add_argument("--hold-s", type=float, default=5.0)
    parser.add_argument("--ways", default=WAYS)
    parser.add_argument("--out")
    options = parser.parse_args()
    if not sys.platform.startswith("linux"):
        raise SystemExit("Linux only")
    if not options.throwaway_machine:
        raise SystemExit("this runs out of memory on purpose; add --throwaway-machine to agree")
    memory = facts("meminfo")
    size_mb = memory["MemTotal"] // 1024 * options.share // 100
    setup = {
        "jobs": options.jobs,
        "size_mb": size_mb,
        "memory_mb": memory["MemTotal"] // 1024,
        "swap_mb": memory["SwapTotal"] // 1024,
        "cores": os.cpu_count(),
        "system": platform.platform(),
        "python": platform.python_version(),
    }
    print(json.dumps(setup), flush=True)
    results = []
    for way in options.ways.split(","):
        results.append(one_way(way, size_mb, options))
        print(json.dumps(results[-1]), flush=True)
        time.sleep(3)
    if options.out:
        Path(options.out).write_text(json.dumps({"setup": setup, "results": results}, indent=2) + "\n")
    return int(any(r["way"] == "sized" and r["right"] != r["jobs"] for r in results))


if __name__ == "__main__":
    if sys.argv[1:2] == ["fill"]:
        fill(int(sys.argv[2]), float(sys.argv[3]), float(sys.argv[4]))
    else:
        sys.exit(main())
