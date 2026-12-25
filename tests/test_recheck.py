import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SOURCE = Path(__file__).parent.parent / "src"
PATIENCE_S = 30
CONFIG = """
[machine]
cpu_idle_floor_pct = 0
memory_free_floor_pct = 1
max_swap_out_mb_per_s = 1000000
sample_s = 0.5
[queue]
kill_grace_s = 1
[defaults]
memory_mb = 1
cpu = 0
"""
PROGRAM = (
    "import sys\n"
    "from cpuplumber import cli, runner\n"
    "from cpuplumber.crowding import Crowding\n"
    "runner.judge = lambda *_: Crowding(cpu_share={share}, others_cpu=8, cores=10, swap_share=0)\n"
    "sys.exit(cli.main())\n"
)
BUSY = PROGRAM.format(share=1)
CALM = PROGRAM.format(share=0)
SHORT_OF_MEMORY = (
    "import sys, time\n"
    "from cpuplumber import cli, runner\n"
    "from cpuplumber.planner import Reading\n"
    "runner.observe = lambda *_: Reading(time.time(), 90, 0, 1e9, 16000, 10)\n"
    "sys.exit(cli.main())\n"
)


class Recheck(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.folder = Path(holder.name)
        (self.folder / "config.toml").write_text(CONFIG)
        self.environment = {
            **{k: v for k, v in os.environ.items() if not k.startswith("CPUPLUMBER_")},
            "PYTHONPATH": str(SOURCE),
            "CPUPLUMBER_CONFIG": str(self.folder / "config.toml"),
            "CPUPLUMBER_STATE_DIR": str(self.folder / "state"),
        }

    def call(self, program, *arguments):
        return subprocess.run(
            [sys.executable, "-c", program, *arguments],
            env=self.environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=PATIENCE_S,
        )

    def ended(self):
        return json.loads(self.call(CALM, "history", "--json").stdout)

    def fails_once(self):
        mark = self.folder / "mark"
        return ["sh", "-c", f"test -e {mark} && exit 0; touch {mark}; exit 3"]

    def test_a_crowded_failure_that_passes_alone_is_a_pass(self):
        result = self.call(BUSY, "run", "--recheck", "--", *self.fails_once())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("using 8.0 of 10 cores", result.stderr)
        self.assertIn("passed when run alone", result.stderr)
        self.assertEqual([job["exit_code"] for job in self.ended()], [0, 3])

    def test_a_real_failure_fails_twice_and_stops(self):
        result = self.call(BUSY, "run", "--recheck", "--", "sh", "-c", "exit 3")
        self.assertEqual(result.returncode, 3)
        self.assertEqual(len(self.ended()), 2)

    def test_a_failure_with_room_is_not_run_again(self):
        result = self.call(CALM, "run", "--recheck", "--", *self.fails_once())
        self.assertEqual(result.returncode, 3)
        self.assertIn("no other program crowded", result.stderr)
        self.assertEqual(len(self.ended()), 1)

    def test_without_the_option_a_crowded_failure_is_only_explained(self):
        result = self.call(BUSY, "run", "--", *self.fails_once())
        self.assertEqual(result.returncode, 3)
        self.assertIn("--recheck", result.stderr)
        self.assertIn("using 8.0 of 10 cores", self.ended()[0]["reason"])

    def test_a_crowded_time_out_is_run_again(self):
        mark = self.folder / "mark"
        script = f"test -e {mark} && exit 0; touch {mark}; sleep 60"
        result = self.call(
            BUSY, "run", "--recheck", "--time-limit", "1s", "--", "sh", "-c", script
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_an_interrupted_job_is_not_run_again(self):
        mark = self.folder / "pid"
        process = subprocess.Popen(
            [sys.executable, "-c", BUSY, "run", "--recheck", "--", "sh", "-c",
             f"echo $$ > {mark}; exec sleep 60"],
            env=self.environment,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(process.wait)
        self.addCleanup(process.terminate)
        deadline = time.monotonic() + PATIENCE_S
        while not (mark.exists() and mark.read_text().strip()):
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        process.send_signal(signal.SIGTERM)
        self.assertEqual(process.wait(PATIENCE_S), 143)
        self.assertEqual(len(self.ended()), 1)

    def test_a_job_over_its_memory_limit_is_ended_and_not_run_again(self):
        script = "import time; x = bytearray(200_000_000); time.sleep(60)"
        result = self.call(
            BUSY, "run", "--recheck", "--memory-limit", "100M", "--", sys.executable, "-c", script
        )
        self.assertEqual(result.returncode, 137, result.stderr)
        self.assertIn("100 MB limit", result.stderr)
        self.assertEqual([job["state"] for job in self.ended()], ["over_memory"])

    def start(self, program, *arguments):
        process = subprocess.Popen(
            [sys.executable, "-c", program, *arguments],
            env=self.environment,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(process.wait)
        self.addCleanup(process.terminate)
        return process

    def until_written(self, path):
        deadline = time.monotonic() + PATIENCE_S
        while not path.exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)

    def test_a_restartable_job_gives_way_and_still_finishes(self):
        first, log = self.folder / "first", self.folder / "log"
        self.start(CALM, "run", "--", "sh", "-c", f"touch {first}; exec sleep 60")
        self.until_written(first)
        result = self.call(
            SHORT_OF_MEMORY, "run", "--restartable", "--", "sh", "-c", f"echo x >> {log}; sleep 2.5"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(log.read_text().split()), 4)
        jobs = self.ended()
        self.assertEqual([job["state"] for job in jobs], ["done"] + ["displaced"] * 3)
        self.assertEqual(len({job["queued_at"] for job in jobs}), 1)

    def test_a_job_not_marked_restartable_is_never_stopped_for_memory(self):
        first = self.folder / "first"
        self.start(CALM, "run", "--", "sh", "-c", f"touch {first}; exec sleep 60")
        self.until_written(first)
        result = self.call(SHORT_OF_MEMORY, "run", "--", "sleep", "2.5")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([job["state"] for job in self.ended()], ["done"])

    def test_a_job_within_its_memory_limit_is_left_alone(self):
        result = self.call(BUSY, "run", "--memory-limit", "1G", "--", "sleep", "1.5")
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
