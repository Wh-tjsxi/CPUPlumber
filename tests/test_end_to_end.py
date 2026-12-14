import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from cpuplumber import processes
from cpuplumber.store import Store

SOURCE = Path(__file__).parent.parent / "src"
PATIENCE_S = 30
CONFIG = """
[machine]
cpu_idle_floor_pct = 0
memory_free_floor_pct = 0
max_swap_out_mb_per_s = 1000000
sample_s = 0.5
[queue]
kill_grace_s = 1
waiter_silent_s = 5
[defaults]
memory_mb = 1
label_memory_floor_mb = 1
cpu = 0
[resources]
seat = 1
[[rule]]
match = "seated"
uses = { seat = 1 }
"""


class EndToEnd(unittest.TestCase):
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
        self.opened = []
        self.addCleanup(self.close_all)
        self.set_interrupt(signal.default_int_handler)

    def close_all(self):
        for process in self.opened:
            if process.poll() is None:
                process.send_signal(signal.SIGCONT)
                process.terminate()
            process.communicate(timeout=PATIENCE_S)

    def set_interrupt(self, handler):
        self.addCleanup(signal.signal, signal.SIGINT, signal.signal(signal.SIGINT, handler))

    def start(self, *arguments, **options):
        process = subprocess.Popen(
            [sys.executable, "-m", "cpuplumber", *arguments],
            env=self.environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            **options,
        )
        self.opened.append(process)
        return process

    def call(self, *arguments, stdin=None):
        return subprocess.run(
            [sys.executable, "-m", "cpuplumber", *arguments],
            env=self.environment,
            capture_output=True,
            text=True,
            input=stdin,
            timeout=PATIENCE_S,
        )

    def jobs(self):
        return json.loads(self.call("status", "--json").stdout)["jobs"]

    def ended(self):
        return json.loads(self.call("history", "--json").stdout)

    def until(self, condition, what):
        deadline = time.monotonic() + PATIENCE_S
        while time.monotonic() < deadline:
            if value := condition():
                return value
            time.sleep(0.05)
        self.fail(f"never happened: {what}")

    def written_pid(self, name):
        path = self.folder / name
        return int(self.until(lambda: path.exists() and path.read_text().strip(), f"{name} written"))

    def assert_ends(self, pid):
        self.until(lambda: pid not in processes.snapshot(), f"process {pid} ends")

    def sleeper(self, name):
        return ["sh", "-c", f"echo $$ > {self.folder / name}; exec sleep 60"]

    def test_output_input_and_exit_code_pass_through(self):
        result = self.call("run", "--", "sh", "-c", "cat; echo oops >&2; exit 7", stdin="hello")
        self.assertEqual((result.returncode, result.stdout), (7, "hello"))
        self.assertIn("oops", result.stderr)

    def test_arguments_are_not_read_by_a_shell(self):
        result = self.call("run", "--", "printf", "%s|", "$HOME; ls", "a b")
        self.assertEqual(result.stdout, "$HOME; ls|a b|")

    def test_death_by_signal_and_missing_commands_use_shell_codes(self):
        self.assertEqual(self.call("run", "--", "sh", "-c", "kill -9 $$").returncode, 137)
        self.assertEqual(self.call("run", "--", "no-such-command-here").returncode, 127)

    def test_time_limit_ends_the_whole_family_even_in_another_session(self):
        script = (
            "import os, subprocess, sys, time\n"
            "child = subprocess.Popen(['sleep', '60'], start_new_session=True)\n"
            f"open({str(self.folder / 'child')!r}, 'w').write(str(child.pid))\n"
            "time.sleep(60)\n"
        )
        result = self.call("run", "--time-limit", "2s", "--", sys.executable, "-c", script)
        self.assertEqual(result.returncode, 124)
        self.assert_ends(self.written_pid("child"))
        self.assertEqual(self.ended()[0]["state"], "timed_out")

    def test_a_command_that_ignores_the_polite_signal_is_still_ended(self):
        script = f"trap '' TERM; echo $$ > {self.folder / 'pid'}; while :; do sleep 0.2; done"
        result = self.call("run", "--time-limit", "1s", "--", "sh", "-c", script)
        self.assertEqual(result.returncode, 124)
        self.assert_ends(self.written_pid("pid"))

    def test_a_background_process_left_behind_is_ended(self):
        result = self.call(
            "run", "--", "sh", "-c", f"sleep 60 & echo $! > {self.folder / 'left'}"
        )
        self.assertEqual(result.returncode, 0)
        self.assert_ends(self.written_pid("left"))

    def test_a_pipe_after_the_command_closes_when_the_command_ends(self):
        began = time.monotonic()
        process = self.start("run", "--time-limit", "60s", "--", "true")
        process.communicate(timeout=20)
        self.assertLess(time.monotonic() - began, 20)

    def test_jobs_started_together_never_share_a_single_resource(self):
        log = self.folder / "log"
        script = f"echo in >> {log}; sleep 0.2; echo out >> {log}"
        together = [
            self.start("run", "--label", "seated", "--", "sh", "-c", script) for _ in range(5)
        ]
        for process in together:
            process.communicate(timeout=60)
            self.assertEqual(process.returncode, 0)
        self.assertEqual(log.read_text().split(), ["in", "out"] * 5)

    def test_cancel_a_waiting_and_a_running_job(self):
        holder = self.start("run", "--label", "seated", "--", *self.sleeper("holder"))
        pid = self.written_pid("holder")
        waiter = self.start("run", "--label", "seated", "--", "true")
        waiting = self.until(
            lambda: [j for j in self.jobs() if "seat is in use" in j["reason"]], "a waiting job"
        )
        self.assertEqual(self.call("cancel", str(waiting[0]["id"])).returncode, 0)
        self.assertEqual(waiter.wait(PATIENCE_S), 125)
        running = [job for job in self.jobs() if job["state"] == "running"]
        self.assertEqual(self.call("cancel", str(running[0]["id"])).returncode, 0)
        self.assertEqual(holder.wait(PATIENCE_S), 125)
        self.assert_ends(pid)
        self.assertEqual(self.call("cancel", "999").returncode, 1)

    def test_a_signal_reaches_the_command_and_its_answer_comes_back(self):
        script = f"trap 'exit 9' TERM; echo $$ > {self.folder / 'pid'}; while :; do sleep 0.1; done"
        process = self.start("run", "--", "sh", "-c", script)
        self.written_pid("pid")
        process.send_signal(signal.SIGTERM)
        self.assertEqual(process.wait(PATIENCE_S), 9)

    def test_a_signal_while_waiting_leaves_the_queue(self):
        self.start("run", "--label", "seated", "--", *self.sleeper("holder"))
        self.written_pid("holder")
        waiter = self.start("run", "--label", "seated", "--", "true")
        self.until(lambda: len(self.jobs()) == 2, "two jobs")
        waiter.send_signal(signal.SIGINT)
        self.assertEqual(waiter.wait(PATIENCE_S), 130)
        self.assertEqual(len(self.jobs()), 1)

    def test_an_interrupt_the_caller_switched_off_leaves_a_waiter_in_the_queue(self):
        holder = self.start("run", "--label", "seated", "--", *self.sleeper("holder"))
        self.written_pid("holder")
        self.set_interrupt(signal.SIG_IGN)
        waiter = self.start("run", "--label", "seated", "--", "true")
        self.until(lambda: len(self.jobs()) == 2, "two jobs")
        waiter.send_signal(signal.SIGINT)
        with self.assertRaises(subprocess.TimeoutExpired):
            waiter.wait(2)
        self.assertEqual(len(self.jobs()), 2)
        holder.terminate()
        self.assertEqual(waiter.wait(PATIENCE_S), 0)

    def test_a_killed_waiter_does_not_block_the_queue(self):
        holder = self.start("run", "--label", "seated", "--", *self.sleeper("holder"))
        self.written_pid("holder")
        dead = self.start("run", "--label", "seated", "--", "true")
        self.until(lambda: len(self.jobs()) == 2, "two jobs")
        dead.kill()
        next_in_line = self.start("run", "--label", "seated", "--", "true")
        self.until(lambda: len(self.jobs()) == 2, "the dead job is dropped")
        holder.terminate()
        self.assertEqual(next_in_line.wait(PATIENCE_S), 0)

    def test_a_frozen_waiter_gives_its_turn_away(self):
        holder = self.start("run", "--label", "seated", "--", *self.sleeper("holder"))
        self.written_pid("holder")
        frozen = self.start("run", "--label", "seated", "--", "true")
        self.until(lambda: len(self.jobs()) == 2, "two jobs")
        frozen.send_signal(signal.SIGSTOP)
        holder.terminate()
        self.assertEqual(self.call("run", "--label", "seated", "--", "true").returncode, 0)
        frozen.send_signal(signal.SIGCONT)
        self.assertEqual(frozen.wait(PATIENCE_S), 0)

    def test_the_guard_ends_the_command_of_a_killed_runner(self):
        runner = self.start("run", "--", *self.sleeper("pid"))
        pid = self.written_pid("pid")
        runner.kill()
        self.assert_ends(pid)
        self.until(lambda: self.ended() and self.ended()[0]["state"] == "lost", "marked lost")

    def test_the_next_command_cleans_up_when_runner_and_guard_are_both_killed(self):
        runner = self.start("run", "--", *self.sleeper("pid"))
        pid = self.written_pid("pid")
        guards = [
            process.pid
            for process in processes.snapshot().values()
            if process.parent == runner.pid and process.pid != pid
        ]
        self.assertEqual(len(guards), 1)
        os.kill(guards[0], signal.SIGKILL)
        runner.kill()
        runner.wait(PATIENCE_S)
        self.assertIn(pid, processes.snapshot())
        self.assertEqual(self.jobs(), [])
        self.assert_ends(pid)

    def test_a_job_inside_a_job_runs_at_once(self):
        inner = [sys.executable, "-m", "cpuplumber", "run", "--use", "seat", "--", "echo", "inner"]
        result = self.call("run", "--use", "seat", "--", *inner)
        self.assertEqual((result.returncode, result.stdout), (0, "inner\n"))
        refused = self.call("run", "--", *inner)
        self.assertEqual(refused.returncode, 125)
        self.assertIn("does not hold seat", refused.stderr)

    def test_the_second_run_uses_what_the_first_one_measured(self):
        command = ("run", "--", sys.executable, "-c", "x = bytearray(60_000_000)")
        self.assertIn("the default", self.call(*command).stderr)
        self.assertIn("past runs of this command", self.call(*command).stderr)
        self.assertGreater(self.ended()[0]["peak_mb"], 50)

    def test_command_arguments_are_not_stored(self):
        self.call("run", "--", "echo", "a-secret-argument")
        stored = b"".join(p.read_bytes() for p in (self.folder / "state").rglob("*") if p.is_file())
        self.assertNotIn(b"a-secret-argument", stored)

    def test_bad_config_and_unknown_resources_stop_the_run(self):
        self.assertEqual(self.call("run", "--use", "piano", "--", "true").returncode, 125)
        (self.folder / "config.toml").write_text("[machine]\nnonsense = 1\n")
        result = self.call("config", "check")
        self.assertEqual(result.returncode, 125)
        self.assertIn("nonsense", result.stderr)


class OnlyOurProcesses(unittest.TestCase):
    def test_a_stranger_with_a_recorded_pid_is_left_alone(self):
        stranger = subprocess.Popen(["sleep", "60"])
        self.addCleanup(stranger.wait)
        self.addCleanup(stranger.kill)
        processes.end_family(None, {f"{stranger.pid}@another birth"}, signal.SIGTERM, 0.2)
        self.assertIsNone(stranger.poll())

    def test_a_newer_state_file_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder))
            with store.transaction() as transaction:
                transaction.connection.execute("PRAGMA user_version = 99")
            with self.assertRaisesRegex(Exception, "another version"):
                Store(Path(folder))


if __name__ == "__main__":
    unittest.main()
