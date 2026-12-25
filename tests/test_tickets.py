import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from cpuplumber import cli, tickets

SOURCE = Path(__file__).parent.parent / "src"
PATIENCE_S = 30
UNFINISHED = 75
CONFIG = """
[machine]
cpu_idle_floor_pct = 0
memory_free_floor_pct = 0
max_swap_out_mb_per_s = 1000000
sample_s = 0.5
[queue]
kill_grace_s = 1
[defaults]
memory_mb = 1
cpu = 0
"""
PLAIN = "import sys; from cpuplumber import cli; sys.exit(cli.main())"
BUSY = (
    "import sys\n"
    "from cpuplumber import cli, runner\n"
    "from cpuplumber.crowding import Crowding\n"
    "runner.judge = lambda *_: Crowding(cpu_share=1, others_cpu=8, cores=10, swap_share=0)\n"
    "sys.exit(cli.main())\n"
)


class Tickets(unittest.TestCase):
    def setUp(self):
        normal = signal.signal(signal.SIGINT, signal.default_int_handler)
        self.addCleanup(signal.signal, signal.SIGINT, normal)
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.folder = Path(holder.name)
        self.state = self.folder / "state"
        (self.folder / "config.toml").write_text(CONFIG)
        self.environment = {
            **{k: v for k, v in os.environ.items() if not k.startswith("CPUPLUMBER_")},
            "PYTHONPATH": str(SOURCE),
            "CPUPLUMBER_CONFIG": str(self.folder / "config.toml"),
            "CPUPLUMBER_STATE_DIR": str(self.state),
        }
        self.addCleanup(self.end_everything)

    def end_everything(self):
        live = json.loads(self.call("status", "--json").stdout)["jobs"]
        if live:
            self.call("cancel", *(str(job["id"]) for job in live))
        self.until(lambda: not json.loads(self.call("status", "--json").stdout)["jobs"])

    def call(self, *arguments, program=PLAIN, **options):
        return subprocess.run(
            [sys.executable, "-c", program, *arguments],
            env=self.environment,
            stdin=options.pop("stdin", subprocess.DEVNULL),
            capture_output=True,
            text=True,
            timeout=PATIENCE_S,
            **options,
        )

    def until(self, true):
        deadline = time.monotonic() + PATIENCE_S
        while not true():
            self.assertLess(time.monotonic(), deadline, "it never happened")
            time.sleep(0.05)

    def unfinished(self, script, *options, program=PLAIN):
        result = self.call(
            "run", "--ticket", "--wait-for", "0.2s", *options, "--", "sh", "-c", script,
            program=program,
        )
        self.assertEqual(result.returncode, UNFINISHED, result.stderr)
        return re.search(r"cpuplumber wait (\d+)", result.stderr)[1]

    def column(self, job_id, name):
        connection = sqlite3.connect(self.state / "queue.sqlite3", timeout=PATIENCE_S)
        try:
            row = connection.execute(f"SELECT {name} FROM jobs WHERE id = ?", (job_id,)).fetchone()
        finally:
            connection.close()
        return row and row[0]

    def test_a_quick_command_gives_its_output_and_code_at_once(self):
        result = self.call("run", "--ticket", "--", "sh", "-c", "echo out; echo err >&2; exit 3")
        self.assertEqual(result.returncode, 3)
        self.assertIn("out\n", result.stdout)
        self.assertIn("err\n", result.stdout)
        self.assertIn("cpuplumber wait 1", result.stderr)

    def test_a_slow_command_gives_a_ticket_and_later_its_result(self):
        go = self.folder / "go"
        ticket = self.unfinished(f"while ! test -e {go}; do sleep 0.1; done; echo late; exit 4")
        again = self.call("wait", ticket, "--wait-for", "0.2s")
        self.assertEqual(again.returncode, UNFINISHED)
        self.assertIn("do not run the command again", again.stderr)
        go.touch()
        for _ in range(2):
            result = self.call("wait", ticket)
            self.assertEqual(result.returncode, 4)
            self.assertIn("late\n", result.stdout)

    def test_the_job_survives_when_everything_around_the_agent_is_killed(self):
        go, ran = self.folder / "go", self.folder / "ran"
        script = f"echo x >> {ran}; while ! test -e {go}; do sleep 0.1; done; echo survived"
        front = subprocess.Popen(
            [sys.executable, "-c", PLAIN, "run", "--ticket", "--", "sh", "-c", script],
            env=self.environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, start_new_session=True,
        )
        ticket = re.search(r"cpuplumber wait (\d+)", front.stderr.readline())[1]
        self.until(ran.exists)
        os.killpg(front.pid, signal.SIGKILL)
        front.communicate(timeout=PATIENCE_S)
        go.touch()
        result = self.call("wait", ticket)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("survived\n", result.stdout)
        self.assertEqual(ran.read_text(), "x\n")

    def test_a_waiting_job_keeps_its_place_when_the_agent_leaves(self):
        first = self.unfinished("exec sleep 60")
        second = self.unfinished("echo second", "--alone")
        self.assertEqual(self.column(int(second), "state"), "waiting")
        self.call("cancel", first)
        result = self.call("wait", second)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("second\n", result.stdout)

    def test_ctrl_c_stops_only_the_waiting(self):
        front = subprocess.Popen(
            [sys.executable, "-c", PLAIN, "run", "--ticket", "--", "sleep", "60"],
            env=self.environment, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        )
        front.stderr.readline()
        self.until(lambda: self.column(1, "state") == "running")
        front.send_signal(signal.SIGINT)
        said = front.communicate(timeout=PATIENCE_S)[1]
        self.assertEqual(front.returncode, 130)
        self.assertIn("cpuplumber wait 1", said)
        self.assertEqual(self.column(1, "state"), "running")

    def test_cancel_ends_the_job(self):
        ticket = self.unfinished("exec sleep 60")
        self.assertEqual(self.call("cancel", ticket).returncode, 0)
        self.assertEqual(self.call("wait", ticket).returncode, 125)
        self.assertEqual(self.column(int(ticket), "state"), "cancelled")

    def test_the_ticket_also_cancels_the_second_run(self):
        mark = self.folder / "mark"
        script = f"test -e {mark} && exec sleep 60; touch {mark}; exit 3"
        ticket = self.unfinished(script, "--recheck", program=BUSY)
        self.until(lambda: self.column(int(ticket) + 1, "state") == "running")
        self.assertEqual(self.call("cancel", ticket).returncode, 0)
        self.assertEqual(self.call("wait", ticket).returncode, 125)
        self.assertEqual(self.column(int(ticket) + 1, "state"), "cancelled")

    def test_a_killed_keeper_is_reported_and_leaves_nothing_running(self):
        ticket = self.unfinished("exec sleep 60")
        self.until(lambda: self.column(int(ticket), "leader"))
        leader = self.column(int(ticket), "leader")
        parent = subprocess.run(
            ["ps", "-o", "ppid=", "-p", str(leader)], capture_output=True, text=True
        ).stdout
        os.kill(int(parent), signal.SIGKILL)
        result = self.call("wait", ticket)
        self.assertEqual(result.returncode, 125)
        self.assertIn("lost", result.stderr)
        self.assertNotEqual(subprocess.run(["ps", "-p", str(leader)], capture_output=True).returncode, 0)

    def test_a_command_that_never_got_a_job_leaves_no_ticket(self):
        result = self.call("run", "--ticket", "--", "no-such-command-here")
        self.assertEqual(result.returncode, 127)
        self.assertIn("cannot run", result.stdout + result.stderr)
        self.assertEqual(list((self.state / "tickets").iterdir()), [])

    def test_inside_a_job_the_command_runs_in_place(self):
        inner = f"{sys.executable} -c '{PLAIN}' run --ticket -- echo inner"
        result = self.call("run", "--", "sh", "-c", inner)
        self.assertEqual((result.returncode, result.stdout), (0, "inner\n"), result.stderr)
        self.assertIsNone(self.column(2, "id"))

    def test_input_from_a_file_reaches_the_command(self):
        (self.folder / "input").write_text("from a file\n")
        with open(self.folder / "input") as file:
            result = self.call("run", "--ticket", "--", "cat", stdin=file)
        self.assertIn("from a file\n", result.stdout)

    def test_an_unknown_ticket_is_an_error(self):
        result = self.call("wait", "99")
        self.assertEqual(result.returncode, 125)
        self.assertIn("no ticket 99", result.stderr)

    def test_only_the_user_can_read_saved_output(self):
        self.call("run", "--ticket", "--", "echo", "secret")
        for path in (self.state / "tickets", self.state / "tickets" / "1"):
            self.assertEqual(path.stat().st_mode & 0o077, 0)


class Progress(unittest.TestCase):
    def test_a_job_that_may_start_is_not_shown_as_waiting_for_nothing(self):
        job = {"state": "granted", "queued_at": time.time(), "started_at": None, "reason": ""}
        with mock.patch("cpuplumber.cli.Store") as store:
            store.return_value.transaction.return_value.__enter__.return_value.job.return_value = job
            self.assertEqual(cli._progress(mock.Mock()), "about to start")


class ClearingOldTickets(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)

    def ended(self, count):
        for number in range(1, count + 1):
            folder = self.root / str(number)
            folder.mkdir()
            (folder / "exit").write_text("0")
            os.utime(folder, (number, number))

    def left(self):
        return sorted(int(folder.name) for folder in self.root.iterdir() if folder.is_dir())

    def test_the_newest_are_kept(self):
        self.ended(tickets.FINISHED_KEPT + 2)
        tickets._forget_old(self.root)
        self.assertEqual(self.left(), list(range(3, tickets.FINISHED_KEPT + 3)))

    def test_another_agent_may_clear_them_at_the_same_moment(self):
        self.ended(3)
        real = tickets.Ticket.code

        def code_then_gone(ticket):
            code = real(ticket)
            if ticket.number == 2:
                shutil.rmtree(ticket.folder)
            return code

        with mock.patch.object(tickets.Ticket, "code", code_then_gone):
            tickets._forget_old(self.root)
        self.assertEqual(self.left(), [1, 3])

    def test_a_stray_file_does_no_harm(self):
        self.ended(1)
        (self.root / ".DS_Store").write_text("")
        tickets._forget_old(self.root)
        self.assertEqual(self.left(), [1])


if __name__ == "__main__":
    unittest.main()
