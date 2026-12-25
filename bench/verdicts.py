"""How often is `cpuplumber run --recheck` right about a failure?

Runs small checks whose right answer is known, on a calm machine and on one that
other programs crowd after the check has started:

  good-calm       a check with a time limit, enough time: passes at once
  good-crowded    the same check while CROWD other processes use the CPU: when it
                  fails, the crowd is to blame and the second run should pass
  broken-calm     a check that always fails: must fail, with no second run
  broken-crowded  the same in a crowd: must still fail after the second run
  broken-greedy   fails while it fills the CPU by itself: must not be excused

The good check fails when its work takes more than SLACK times as long as on the
calm machine, like a test with a time limit.

  python3 bench/verdicts.py --runs 5 --out results.json

Uses a temporary state folder and no config file, so it never touches your own
queue. Every process ends by itself. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent / "src"
CASES = ("good-calm", "good-crowded", "broken-calm", "broken-crowded", "broken-greedy")
PATIENCE_S = 120


def spin(rounds: int) -> float:
    began = time.perf_counter()
    total = 0
    for value in range(rounds):
        total += value * value
    return time.perf_counter() - began


def burn(until: float) -> None:
    while time.time() < until:
        spin(20_000)


def check(kind: str, rounds: int, limit_s: float, mark: str) -> int:
    with open(mark, "a") as file:
        file.write("started\n")
    if kind == "greedy":
        helpers = [
            multiprocessing.Process(target=spin, args=(rounds,)) for _ in range(os.cpu_count() or 1)
        ]
        for helper in helpers:
            helper.start()
        for helper in helpers:
            helper.join()
        return 1
    took = spin(rounds)
    if kind == "broken":
        return 1
    return int(took > limit_s)


def one_run(case: str, rounds: int, limit_s: float, options: argparse.Namespace) -> dict[str, object]:
    code, _, place = case.partition("-")
    kind = "greedy" if place == "greedy" else code
    with tempfile.TemporaryDirectory() as folder:
        mark = Path(folder) / "mark"
        environment = {
            **os.environ,
            "PYTHONPATH": str(SOURCE),
            "CPUPLUMBER_STATE_DIR": folder,
            "CPUPLUMBER_CONFIG": str(Path(folder) / "none.toml"),
        }
        process = subprocess.Popen(
            [sys.executable, "-m", "cpuplumber", "run", "--recheck", "--memory", "200M",
             "--label", case, "--",
             sys.executable, __file__, "check", kind, str(rounds), str(limit_s), str(mark)],
            env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, text=True,
        )
        crowd = []
        if place == "crowded":
            began = time.monotonic()
            while not mark.exists() and time.monotonic() - began < PATIENCE_S:
                time.sleep(0.02)
            until = time.time() + options.crowd_s
            crowd = [
                multiprocessing.Process(target=burn, args=(until,), daemon=True)
                for _ in range(options.crowd)
            ]
            for one in crowd:
                one.start()
        said = process.communicate(timeout=PATIENCE_S)[1]
        for one in crowd:
            one.join()
        runs = len(mark.read_text().splitlines())
    expected_exit = 0 if code == "good" else 1
    expected_runs = {"good-crowded": (1, 2), "broken-crowded": (2,)}.get(case, (1,))
    return {
        "case": case,
        "exit": process.returncode,
        "runs": runs,
        "right": process.returncode == expected_exit and runs in expected_runs,
        "said": [line for line in said.splitlines() if "started:" not in line],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--work-s", type=float, default=3.0)
    parser.add_argument("--slack", type=float, default=1.6)
    parser.add_argument("--crowd", type=int, default=3 * (os.cpu_count() or 1))
    parser.add_argument("--crowd-s", type=float, default=8.0)
    parser.add_argument("--out")
    options = parser.parse_args()
    rounds = int(3_000_000 * options.work_s / spin(3_000_000))
    limit_s = options.slack * spin(rounds)
    results = []
    for number in range(options.runs):
        for case in CASES:
            result = {"run": number + 1, **one_run(case, rounds, limit_s, options)}
            results.append(result)
            print(json.dumps(result), flush=True)
    print()
    for case in CASES:
        mine = [result for result in results if result["case"] == case]
        twice = sum(result["runs"] == 2 for result in mine)
        right = sum(bool(result["right"]) for result in mine)
        print(f"{case:<15} right {right} of {len(mine)}, run twice {twice}")
    if options.out:
        setup = {
            "work_s": options.work_s,
            "slack": options.slack,
            "crowd": options.crowd,
            "crowd_s": options.crowd_s,
            "cores": os.cpu_count(),
            "system": platform.platform(),
            "python": platform.python_version(),
        }
        Path(options.out).write_text(json.dumps({"setup": setup, "results": results}, indent=2) + "\n")


if __name__ == "__main__":
    if sys.argv[1:2] == ["check"]:
        sys.exit(check(sys.argv[2], int(sys.argv[3]), float(sys.argv[4]), sys.argv[5]))
    main()
