"""Does a busy machine make a good test suite fail, and what prevents it?

Runs a test suite that passes on a calm machine, next to HEAVY jobs that each
keep WORKERS processes busy with pure CPU work. Ways to start them:

  alone         the suite by itself; the benchmark stops if it does not pass
  direct        everything starts at once
  limit:N       everything starts through a plain limit of N jobs at a time
  cpuplumber    everything starts through `cpuplumber run`
  cpuplumber:P  the same, with cpu_idle_floor_pct set to P
  cpuplumber:P/S  the same, with sample_s set to S as well
  recheck       the same as cpuplumber, and the suite runs with --recheck
  robosled      everything starts through `robosled run` (give --robosled PATH)

The code under test never changes, so a suite that passes alone and fails in
another way failed because of the machine.

  python3 bench/false_failures.py --folder PROJECT -- COMMAND [ARGUMENTS]

Uses a temporary state folder and no config file, so it never touches your own
queue. Every heavy job ends by itself. Standard library only.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from multiprocessing import Pool
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / "src"
WAYS = "alone,direct,limit:2,cpuplumber"
RUN_LIMIT_S = 240
REST_S = 3


def spin(rounds: int) -> int:
    total = 0
    for value in range(rounds):
        total += value * value
    return total


def heavy(workers: int, rounds: int) -> None:
    with Pool(workers) as pool:
        pool.map(spin, [rounds] * workers)


def rounds_for(seconds: float) -> int:
    began = time.perf_counter()
    spin(3_000_000)
    return int(3_000_000 * seconds / (time.perf_counter() - began))


def limited(folder: Path, limit: int, command: list[str]) -> int:
    slots = [open(folder / f"slot-{number}", "w") for number in range(limit)]
    while True:
        for slot in slots:
            try:
                fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return subprocess.run(command).returncode
            except BlockingIOError:
                pass
        time.sleep(0.1)


def wrapped(
    way: str, state: Path, options: argparse.Namespace, command: list[str], cores: int
) -> list[str]:
    name, _, setting = way.partition(":")
    if name == "limit":
        return [sys.executable, __file__, "limited", str(state), setting, *command]
    if name in ("cpuplumber", "recheck"):
        needs = ["--cpu", str(cores), "--memory", options.memory]
        if name == "recheck" and command == options.command:
            needs.append("--recheck")
        return [sys.executable, "-m", "cpuplumber", "run", *needs, "--", *command]
    if name == "robosled":
        return [options.robosled, "run", "--restart=yes", "--mem", options.memory, "--", *command]
    return command


def one_run(way: str, rounds: int, options: argparse.Namespace) -> dict[str, object]:
    with tempfile.TemporaryDirectory() as folder:
        state = Path(folder)
        config = state / "config.toml"
        if way.startswith("cpuplumber:"):
            floor, _, sample_s = way.partition(":")[2].partition("/")
            config.write_text(
                f"[machine]\ncpu_idle_floor_pct = {floor}\nsample_s = {sample_s or 5}\n"
            )
        own = state / "robosled"
        own.mkdir(mode=0o700)
        environment = {
            **os.environ,
            "PYTHONPATH": str(SOURCE),
            "CPUPLUMBER_STATE_DIR": folder,
            "CPUPLUMBER_CONFIG": str(config),
            "ROBOSLED_STATE_DIR": str(own),
        }
        job = [sys.executable, __file__, "heavy", str(options.workers), str(rounds)]
        commands = [job] * (0 if way == "alone" else options.heavy)
        commands.insert(len(commands) // 2, options.command)
        suite_at = commands.index(options.command)
        began = time.monotonic()
        processes = []
        for index, command in enumerate(commands):
            output = open(state / f"output-{index}", "w")
            processes.append(
                subprocess.Popen(
                    wrapped(
                        way, state, options, command,
                        options.suite_cores if index == suite_at else options.workers,
                    ),
                    cwd=options.folder,
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                )
            )
        ended: dict[int, float] = {}
        try:
            while len(ended) < len(processes):
                if time.monotonic() - began > RUN_LIMIT_S:
                    raise SystemExit(f"{way}: not finished after {RUN_LIMIT_S} s")
                for index, process in enumerate(processes):
                    if index not in ended and process.poll() is not None:
                        ended[index] = time.monotonic() - began
                time.sleep(0.05)
        finally:
            for process in processes:
                if process.poll() is None:
                    process.terminate()
        text = (state / f"output-{suite_at}").read_text(errors="replace")
        lines = [line.strip() for line in text.splitlines()]
        failures = [
            line for line in lines
            if line.startswith(("FAIL", "--- FAIL")) or line.endswith("... FAILED")
        ]
        return {
            "way": way,
            "suite_exit": processes[suite_at].returncode,
            "suite_answer_s": round(ended[suite_at], 2),
            "all_done_s": round(max(ended.values()), 2),
            "failed_tests": sorted(set(failures)),
            "said": [line for line in lines if line.startswith("cpuplumber:")],
            "heavy_exits": [p.returncode for i, p in enumerate(processes) if i != suite_at],
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--folder", default=".")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--heavy", type=int, default=6)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--work-s", type=float, default=4.0)
    parser.add_argument("--suite-cores", type=int, default=4)
    parser.add_argument("--ways", default=WAYS, help="comma separated, see above")
    parser.add_argument("--robosled", help="path of the robosled program")
    parser.add_argument("--memory", default="1G")
    parser.add_argument("--out")
    parser.add_argument("command", nargs="+")
    options = parser.parse_args()
    ways = options.ways.split(",")
    rounds = rounds_for(options.work_s)
    results = []
    for number in range(options.runs):
        shift = number % len(ways)
        for way in ways[shift:] + ways[:shift]:
            result = {"run": number + 1, **one_run(way, rounds, options)}
            results.append(result)
            print(json.dumps(result), flush=True)
            if way == "alone" and result["suite_exit"] != 0:
                raise SystemExit("the suite does not pass alone, so nothing can be learned from it")
            time.sleep(REST_S)
    print()
    for way in ways:
        mine = [result for result in results if result["way"] == way]
        failed = sum(result["suite_exit"] != 0 for result in mine)
        answer = statistics.median(result["suite_answer_s"] for result in mine)
        total = statistics.median(result["all_done_s"] for result in mine)
        print(f"{way:<14} suite failed {failed} of {len(mine)}, answer {answer:.1f} s, all {total:.1f} s")
    if options.out:
        setup = {
            "command": options.command,
            "heavy": options.heavy,
            "workers": options.workers,
            "work_s": options.work_s,
            "suite_cores": options.suite_cores,
            "memory": options.memory,
            "cores": os.cpu_count(),
            "system": platform.platform(),
            "python": platform.python_version(),
        }
        Path(options.out).write_text(json.dumps({"setup": setup, "results": results}, indent=2) + "\n")


if __name__ == "__main__":
    if sys.argv[1:2] == ["heavy"]:
        heavy(int(sys.argv[2]), int(sys.argv[3]))
    elif sys.argv[1:2] == ["limited"]:
        sys.exit(limited(Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4:]))
    else:
        main()
