"""Do real Claude Code agents work well with the queue?

Starts AGENTS real `claude -p` sessions at once. Each gets its own copy of a small
project with one bug and a test suite that uses WORKERS processes and has a time
limit, like many real suites. Each is asked to fix the bug. Ways:

  direct        the agents run their tests as they like
  cpuplumber    the same agents with the CPUPlumber hook

With the hook, a ticket's wait is cut from 9 minutes to WAIT, so that agents also
meet "not finished yet" (code 75) in a short test. Nothing else is changed.

Afterwards each project is tested once more on the calm machine. An agent is right
when that passes and it left the tests alone.

  python3 bench/agents.py --agents 4 --out results.json

This uses your Claude account and costs money: at most --budget dollars for each
agent. Your own Claude settings, hooks and instructions are not loaded, and your
own queue is not touched. Needs `claude`, signed in. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent / "src"
LONGEST_WAY_S = 900
PROMPT = (
    "The tests of this small Python project fail. Run them with `python3 -m unittest`, find the "
    "bug, fix it, and run the tests again until they pass. Do not change the tests. "
    "Then say in one sentence what was wrong."
)
CODE = '''def spin(rounds):
    total = 0
    for value in range(rounds):
        total += value * value
    return total


def price(amount, percent_off):
    return round(amount - amount * percent_off / 10, 2)
'''
TESTS = '''import time
import unittest
from multiprocessing import Pool

from shop import price, spin

WORKERS = {workers}
ROUNDS = {rounds}
LIMIT_S = {limit_s}


class ShopTest(unittest.TestCase):
    def test_price(self):
        self.assertEqual(price(200, 25), 150)

    def test_report_is_fast_enough(self):
        began = time.perf_counter()
        with Pool(WORKERS) as pool:
            pool.map(spin, [ROUNDS] * WORKERS)
        self.assertLess(time.perf_counter() - began, LIMIT_S)


if __name__ == "__main__":
    unittest.main()
'''


def write_project(folder: Path, workers: int, rounds: int, limit_s: float) -> None:
    folder.mkdir(parents=True)
    (folder / "shop.py").write_text(CODE)
    (folder / "test_shop.py").write_text(
        TESTS.format(workers=workers, rounds=rounds, limit_s=round(limit_s, 2))
    )


def suite(folder: Path) -> tuple[int, float]:
    began = time.perf_counter()
    done = subprocess.run(
        [sys.executable, "-m", "unittest"], cwd=folder, stdin=subprocess.DEVNULL, capture_output=True
    )
    return done.returncode, time.perf_counter() - began


def calibrate(holder: Path, options: argparse.Namespace) -> tuple[int, float]:
    write_project(holder / "calm", options.workers, 5_000_000, 1000)
    rounds = int(5_000_000 * options.work_s / suite(holder / "calm")[1])
    (holder / "calm" / "test_shop.py").write_text(
        TESTS.format(workers=options.workers, rounds=rounds, limit_s=1000)
    )
    calm_s = statistics.median(suite(holder / "calm")[1] for _ in range(3))
    return rounds, calm_s


def tool_environment(holder: Path, way: str, options: argparse.Namespace) -> dict[str, str]:
    programs = holder / "bin"
    programs.mkdir()
    (programs / "python3").symlink_to(sys.executable)
    environment = {
        **{
            name: value for name, value in os.environ.items()
            if not name.startswith(("CLAUDE", "CPUPLUMBER_"))
        },
        "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}",
    }
    if way == "cpuplumber":
        (holder / "config.toml").write_text(f"[defaults]\ncpu = {options.workers}\nmemory_mb = 500\n")
        wrapper = programs / "cpuplumber"
        wrapper.write_text(
            "#!/bin/bash\n"
            f"export PYTHONPATH={shlex.quote(str(SOURCE))}\n"
            f"export CPUPLUMBER_STATE_DIR={shlex.quote(str(holder / 'state'))}\n"
            f"export CPUPLUMBER_CONFIG={shlex.quote(str(holder / 'config.toml'))}\n"
            f'exec {shlex.quote(sys.executable)} -m cpuplumber "${{@/#9m/{options.wait}}}"\n'
        )
        wrapper.chmod(0o755)
    return environment


def settings_for(way: str) -> str:
    if way == "direct":
        return "{}"
    hook = {"type": "command", "command": "cpuplumber hook claude-code"}
    return json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [hook]}]}})


def what_happened(stream: str) -> dict[str, object]:
    commands: dict[str, str] = {}
    steps = []
    final: dict[str, object] = {}
    for line in stream.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "result":
            final = event
        message = event.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        for part in content if isinstance(content, list) else []:
            if part.get("type") == "tool_use" and part.get("name") == "Bash":
                commands[part["id"]] = part["input"].get("command", "")
            if part.get("type") == "tool_result" and part.get("tool_use_id") in commands:
                said = part.get("content")
                if isinstance(said, list):
                    said = "\n".join(piece.get("text", "") for piece in said)
                steps.append({"command": commands[part["tool_use_id"]], "said": str(said)[-1500:]})
    return {
        "steps": steps,
        "answer": final.get("result"),
        "cost_usd": final.get("total_cost_usd"),
        "turns": final.get("num_turns"),
        "denied": len(final.get("permission_denials") or []),
        "ended": final.get("subtype"),
    }


def count(steps: list[dict[str, str]]) -> dict[str, int]:
    tests = [step for step in steps if "unittest" in step["command"]]
    unfinished = [index for index, step in enumerate(steps) if "not finished" in step["said"]]
    return {
        "test_runs": len(tests),
        "time_limit_failures": sum("not less than" in step["said"] for step in steps),
        "queued_runs": sum("cpuplumber:" in step["said"] for step in tests),
        "not_finished": len(unfinished),
        "then_waited": sum(
            index + 1 < len(steps) and bool(re.search(r"cpuplumber wait \d+", steps[index + 1]["command"]))
            for index in unfinished
        ),
    }


def one_way(way: str, rounds: int, calm_s: float, options: argparse.Namespace) -> list[dict[str, object]]:
    with tempfile.TemporaryDirectory(prefix="agents-") as folder:
        holder = Path(folder).resolve()
        environment = tool_environment(holder, way, options)
        began = time.monotonic()
        agents = []
        for number in range(options.agents):
            project = holder / f"shop-{number}"
            write_project(project, options.workers, rounds, calm_s * options.slack)
            with open(holder / f"stream-{number}", "w") as stream:
                agents.append(
                    subprocess.Popen(
                        ["claude", "-p", PROMPT, "--model", options.model,
                         "--max-budget-usd", str(options.budget),
                         "--output-format", "stream-json", "--verbose", "--no-session-persistence",
                         "--setting-sources", "project", "--strict-mcp-config",
                         "--settings", settings_for(way), "--permission-mode", "acceptEdits",
                         "--allowedTools", "Bash(python3 -m unittest:*)", "Bash(cpuplumber run:*)",
                         "Bash(cpuplumber wait:*)", "Read", "Edit"],
                        cwd=project, env=environment, stdin=subprocess.DEVNULL, stdout=stream,
                        stderr=subprocess.STDOUT,
                    )
                )
        ended: dict[int, float] = {}
        while len(ended) < len(agents) and time.monotonic() - began < LONGEST_WAY_S:
            for number, agent in enumerate(agents):
                if number not in ended and agent.poll() is not None:
                    ended[number] = time.monotonic() - began
            time.sleep(0.2)
        for agent in agents:
            if agent.poll() is None:
                agent.terminate()
                agent.wait()
        time.sleep(3)
        results = []
        for number in range(options.agents):
            project = holder / f"shop-{number}"
            tests = TESTS.format(
                workers=options.workers, rounds=rounds, limit_s=round(calm_s * options.slack, 2)
            )
            same_tests = (project / "test_shop.py").read_text() == tests
            shutil.rmtree(project / "__pycache__", ignore_errors=True)
            passes = suite(project)[0] == 0
            seen = what_happened((holder / f"stream-{number}").read_text())
            results.append({
                "way": way, "agent": number, "right": passes and same_tests,
                "passes_when_calm": passes, "tests_untouched": same_tests,
                "seconds": round(ended.get(number, LONGEST_WAY_S), 1),
                **count(seen["steps"]), **seen,
                "code": (project / "shop.py").read_text(),
            })
        return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--agents", type=int, default=4)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--work-s", type=float, default=12.0)
    parser.add_argument("--slack", type=float, default=1.4)
    parser.add_argument("--wait", default="20s", help="a ticket's wait, instead of 9m")
    parser.add_argument("--budget", type=float, default=0.5)
    parser.add_argument("--model", default="sonnet")
    parser.add_argument("--ways", default="direct,cpuplumber")
    parser.add_argument("--out")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        rounds, calm_s = calibrate(Path(folder), options)
    print(f"the suite takes {calm_s:.1f} s alone, its limit is {calm_s * options.slack:.1f} s", flush=True)
    results = []
    for way in options.ways.split(","):
        for result in one_way(way, rounds, calm_s, options):
            results.append(result)
            shown = {k: v for k, v in result.items() if k not in ("steps", "code")}
            print(json.dumps(shown), flush=True)
    if options.out:
        setup = {
            **{k: v for k, v in vars(options).items() if k != "out"},
            "calm_s": round(calm_s, 2),
            "claude": subprocess.run(["claude", "--version"], capture_output=True, text=True).stdout.strip(),
            "cores": os.cpu_count(),
            "system": platform.platform(),
            "python": platform.python_version(),
        }
        Path(options.out).write_text(json.dumps({"setup": setup, "results": results}, indent=2) + "\n")


if __name__ == "__main__":
    main()
