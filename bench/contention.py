"""Many parallel jobs on one computer, with and without CPUPlumber.

Starts JOBS jobs at the same moment, like several coding agents each running a
test suite. Each job starts WORKERS processes that each do WORK_S seconds of
pure CPU work (timed on this machine at rest). Two ways:

  direct      every job starts at once
  cpuplumber  every job goes through `cpuplumber run --cpu WORKERS`

While the jobs run, a probe does a small fixed task every 0.2 s, like a person
typing in an editor or running a quick command. Its slowdown is the time it
took divided by its time on an idle machine.

  python3 bench/contention.py                 3 runs of each way, about 5 minutes
  python3 bench/contention.py --runs 1        a quick look

Uses a temporary state folder and no config file, so it never touches your own
queue. Ctrl-C ends every process it started. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from multiprocessing import Pool
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / "src"
sys.path.insert(0, str(SOURCE))

from cpuplumber.machine import read_counters  # noqa: E402

PROBE_EVERY_S = 0.2
PROBE_TARGET_S = 0.005
CALM_IDLE_PCT = 60
CALM_WAIT_S = 20
RUN_LIMIT_S = 240


def spin(rounds: int) -> int:
    total = 0
    for value in range(rounds):
        total += value * value
    return total


def rounds_for(seconds: float) -> int:
    rounds = 100_000
    while True:
        started = time.perf_counter()
        spin(rounds)
        took = time.perf_counter() - started
        if took > 0.05:
            return int(rounds * seconds / took)
        rounds *= 4


def job(workers: int, rounds: int) -> None:
    with Pool(workers) as pool:
        pool.map(spin, [rounds] * workers)


def idle_pct(seconds: float = 1.0) -> float:
    before = read_counters(time.time())
    time.sleep(seconds)
    after = read_counters(time.time())
    ticks = after.cpu_total - before.cpu_total
    return (after.cpu_idle - before.cpu_idle) * 100 / ticks if ticks else 0.0


def wait_for_calm() -> float:
    deadline = time.monotonic() + CALM_WAIT_S
    idle = idle_pct()
    while idle < CALM_IDLE_PCT and time.monotonic() < deadline:
        idle = idle_pct()
    return idle


def command_for(way: str, workers: int, rounds: int) -> list[str]:
    inner = [sys.executable, str(Path(__file__).resolve()), "job",
             "--workers", str(workers), "--rounds", str(rounds)]
    if way == "direct":
        return inner
    return [sys.executable, "-m", "cpuplumber", "run", "--quiet", "--label", "bench-job",
            "--cpu", str(workers), "--memory", "300M", "--", *inner]


def one_run(way: str, jobs: int, workers: int, rounds: int, probe_rounds: int,
            probe_idle_s: float) -> dict:
    calm = wait_for_calm()
    with tempfile.TemporaryDirectory(prefix="cpuplumber-bench-") as state:
        environment = {
            **os.environ,
            "PYTHONPATH": str(SOURCE),
            "CPUPLUMBER_STATE_DIR": state,
            "CPUPLUMBER_CONFIG": str(Path(state) / "no-config.toml"),
        }
        started = time.monotonic()
        children = [
            subprocess.Popen(command_for(way, workers, rounds), env=environment,
                             start_new_session=True, stdout=subprocess.DEVNULL)
            for _ in range(jobs)
        ]
        ended: dict[int, float] = {}
        slowdowns: list[float] = []
        try:
            while len(ended) < jobs:
                if time.monotonic() - started > RUN_LIMIT_S:
                    raise TimeoutError(f"{way} run passed {RUN_LIMIT_S} s")
                probe_started = time.perf_counter()
                spin(probe_rounds)
                slowdowns.append((time.perf_counter() - probe_started) / probe_idle_s)
                for index, child in enumerate(children):
                    if index not in ended and child.poll() is not None:
                        ended[index] = time.monotonic() - started
                time.sleep(PROBE_EVERY_S)
        finally:
            stop(children)
    slowdowns.sort()
    return {
        "way": way,
        "idle_pct_before": round(calm, 1),
        "wall_s": round(max(ended.values()), 2),
        "job_end_s": [round(ended[i], 2) for i in sorted(ended)],
        "failed_jobs": sum(1 for child in children if child.returncode != 0),
        "probe_count": len(slowdowns),
        "probe_slowdown_p50": round(statistics.median(slowdowns), 2),
        "probe_slowdown_p95": round(slowdowns[int(0.95 * (len(slowdowns) - 1))], 2),
        "probe_slowdown_max": round(slowdowns[-1], 2),
    }


def stop(children: list[subprocess.Popen]) -> None:
    for child in children:
        if child.poll() is None:
            try:
                os.killpg(child.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    for child in children:
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()


def machine() -> dict:
    counters = read_counters(time.time())
    model = platform.processor()
    if sys.platform == "darwin":
        model = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"],
                               capture_output=True, text=True).stdout.strip()
    elif Path("/proc/cpuinfo").exists():
        names = [line.split(":", 1)[1].strip() for line in
                 Path("/proc/cpuinfo").read_text().splitlines() if line.startswith("model name")]
        model = names[0] if names else model
    return {
        "system": f"{platform.system()} {platform.release()}",
        "mac_version": platform.mac_ver()[0] or None,
        "cpu": model,
        "cores": counters.cores,
        "memory_gb": round(counters.memory_total_mb / 1024, 1),
        "python": platform.python_version(),
    }


def spread(values: list[float]) -> str:
    return f"{statistics.median(values):g} ({min(values):g} to {max(values):g})"


def summary(runs: list[dict]) -> str:
    lines = [
        "| Way | n | Wall time, s | Probe slowdown, median | Probe slowdown, p95 | Failed jobs |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for way in ("direct", "cpuplumber"):
        mine = [run for run in runs if run["way"] == way]
        if not mine:
            continue
        lines.append(
            f"| {way} | {len(mine)} | {spread([r['wall_s'] for r in mine])} | "
            f"{spread([r['probe_slowdown_p50'] for r in mine])}x | "
            f"{spread([r['probe_slowdown_p95'] for r in mine])}x | "
            f"{sum(r['failed_jobs'] for r in mine)} |"
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    actions = parser.add_subparsers(dest="action")
    inner = actions.add_parser("job")
    inner.add_argument("--workers", type=int, required=True)
    inner.add_argument("--rounds", type=int, required=True)
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--work-s", type=float, default=4.0)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--out", type=Path)
    options = parser.parse_args()
    if options.action == "job":
        job(options.workers, options.rounds)
        return 0

    rounds = rounds_for(options.work_s)
    probe_rounds = rounds_for(PROBE_TARGET_S)
    probe_idle_s = min(_timed(probe_rounds) for _ in range(20))
    record = {
        "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "machine": machine(),
        "settings": {"jobs": options.jobs, "workers": options.workers,
                     "work_s": options.work_s, "runs": options.runs,
                     "probe_idle_ms": round(probe_idle_s * 1000, 2)},
        "runs": [],
    }
    print(json.dumps(record["machine"]), file=sys.stderr)
    for index in range(options.runs):
        order = ("direct", "cpuplumber") if index % 2 == 0 else ("cpuplumber", "direct")
        for way in order:
            result = one_run(way, options.jobs, options.workers, rounds, probe_rounds,
                             probe_idle_s)
            record["runs"].append(result)
            print(json.dumps(result), file=sys.stderr)
    record["summary"] = summary(record["runs"])
    print(record["summary"])
    if options.out:
        options.out.parent.mkdir(parents=True, exist_ok=True)
        options.out.write_text(json.dumps(record, indent=2) + "\n")
    return 0


def _timed(rounds: int) -> float:
    started = time.perf_counter()
    spin(rounds)
    return time.perf_counter() - started


if __name__ == "__main__":
    sys.exit(main())
