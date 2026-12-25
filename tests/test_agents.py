import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from cpuplumber.agents import answer, has_hook, queued, with_hook, without_hook

SOURCE = Path(__file__).parent.parent / "src"


class Rewriting(unittest.TestCase):
    def test_tests_are_queued_and_rechecked(self):
        for command in (
            "npm test",
            "pnpm run test -- --run",
            "npx vitest run",
            "python -m pytest -n 4",
            "uv run pytest",
            "cargo test --workspace",
            "go test ./...",
            "./gradlew test",
        ):
            with self.subTest(command):
                self.assertEqual(queued(command), f"cpuplumber run --recheck -- {command}")

    def test_builds_are_queued_but_not_repeated(self):
        for command in ("npm run build", "cargo build --release", "npx tsc --noEmit", "make"):
            with self.subTest(command):
                self.assertEqual(queued(command), f"cpuplumber run -- {command}")

    def test_what_stands_around_the_command_stays(self):
        run = "cpuplumber run --recheck --"
        for command, expected in (
            ("npm test 2>&1 | tail -20", f"{run} npm test 2>&1 | tail -20"),
            ("cd web && npm test", f"cd web && {run} npm test"),
            ('cd "my app" && npm test', f'cd "my app" && {run} npm test'),
            ("CI=1 npm test && echo ok", f"CI=1 {run} npm test && echo ok"),
        ):
            with self.subTest(command):
                self.assertEqual(queued(command), expected)

    def test_a_command_after_other_commands_is_queued(self):
        run = "cpuplumber run --recheck --"
        for before in (
            "ls -la; ",
            "ls -la && ",
            "ls -R . | head -50; ",
            "rm -rf build && ",
            "sed -i '' 's|a / 10|a / 100|' shop.py; uptime; ",
            "npm run lint 2>&1 || ",
            "echo \"it's; here\" > note.txt\n",
            "cat > shop.py <<'EOF'\ndef one():\n    return '(;'  # $(x)\nEOF\n",
            "cd web; export CI=1; NODE_ENV=test ",
        ):
            with self.subTest(before):
                self.assertEqual(queued(f"{before}npm test 2>&1"), f"{before}{run} npm test 2>&1")

    def test_the_first_heavy_command_is_queued(self):
        for command, expected in (
            ("npm test; ls; npm test", "cpuplumber run --recheck -- npm test; ls; npm test"),
            ("ls; npm run build && npm test", "ls; cpuplumber run -- npm run build && npm test"),
        ):
            with self.subTest(command):
                self.assertEqual(queued(command), expected)

    def test_a_long_command_is_read_quickly(self):
        began = time.perf_counter()
        self.assertIsNone(queued("echo 'a' \"b\" | cat; " * 3000 + "echo 'open"))
        self.assertLess(time.perf_counter() - began, 2)

    def test_everything_else_is_left_alone(self):
        for command in (
            "",
            "ls",
            "git commit -m 'npm test'",
            "echo npm test",
            "npm run test:watch",
            "npm testing",
            "npm install",
            "make deploy",
            "npx vitest --watch",
            "cpuplumber run -- npm test",
            "cd $(pwd) && npm test",
            "X=$(date) npm test",
            "echo 'one; npm test'",
            'git commit -m "one\nnpm test"',
            "echo one # two; npm test",
            "(cd web; npm test)",
            "npm start & npm test",
            "cat > run.sh <<'EOF'\nnpm test\nEOF",
            "cat > run.sh <<EOF\nls\nnpm test\nEOF\nls",
        ):
            with self.subTest(command):
                self.assertIsNone(queued(command))


class Answering(unittest.TestCase):
    def call(self, **tool_input):
        return {"tool_name": "Bash", "tool_input": tool_input}

    def test_the_answer_never_decides_about_permission(self):
        output = answer(self.call(command="npm test"))["hookSpecificOutput"]
        self.assertNotIn("permissionDecision", output)

    def rewritten(self, command, **more):
        output = answer(self.call(command=command, **more))["hookSpecificOutput"]
        return output["updatedInput"]["command"]

    def test_a_simple_command_gets_a_ticket_that_answers_before_the_time_limit(self):
        for command in ("npm test", "cd web && npm test 2>&1 | tail -20", "npm test >&2"):
            with self.subTest(command):
                self.assertIn("run --ticket --wait-for 9m --recheck --", self.rewritten(command))

    def test_no_ticket_when_something_after_it_depends_on_the_result(self):
        for command in (
            "npm test && git push",
            "npm test | tee log && git push",
            "npm test || echo failed",
            "npm test; echo $?",
            "npm test\ngit push",
            "npm test &",
        ):
            with self.subTest(command):
                self.assertNotIn("--ticket", self.rewritten(command))

    def test_no_ticket_when_a_pipe_could_hide_that_it_is_not_finished(self):
        for command in (
            "npm test 2>&1 | grep FAIL",
            "npm test 2>&1 | tail -20 | grep FAIL",
            "npm test | wc -l",
            "npm test 2>/dev/null | tail -20",
            "npm test > log 2>&1 | tail -20",
        ):
            with self.subTest(command):
                self.assertNotIn("--ticket", self.rewritten(command))

    def test_a_pipe_that_shows_the_end_keeps_the_ticket(self):
        for command in ("npm test 2>&1 | tail -20", "npm test |tee log | head -50", "npm test | cat"):
            with self.subTest(command):
                self.assertIn("--ticket", self.rewritten(command))

    def test_a_background_command_needs_no_ticket(self):
        self.assertNotIn("--ticket", self.rewritten("npm test", run_in_background=True))

    def test_other_input_is_kept_and_the_wait_is_allowed_for(self):
        output = answer(self.call(command="npm test", description="Tests", timeout=1000))
        self.assertEqual(
            output["hookSpecificOutput"]["updatedInput"],
            {
                "command": "cpuplumber run --ticket --wait-for 9m --recheck -- npm test",
                "description": "Tests",
                "timeout": 600_000,
            },
        )

    def test_a_background_command_gets_no_time_limit(self):
        output = answer(self.call(command="npm test", run_in_background=True))
        self.assertNotIn("timeout", output["hookSpecificOutput"]["updatedInput"])

    def test_other_tools_and_light_commands_get_no_answer(self):
        self.assertIsNone(answer({"tool_name": "Read", "tool_input": {"command": "npm test"}}))
        self.assertIsNone(answer(self.call(command="ls")))
        self.assertIsNone(answer({}))


class Settings(unittest.TestCase):
    other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "mine"}]}

    def test_adding_and_removing_gives_back_the_same_settings(self):
        for before in (
            {},
            {"model": "x"},
            {"hooks": {"Stop": [self.other]}},
            {"hooks": {"PreToolUse": [self.other]}, "model": "x"},
        ):
            with self.subTest(before):
                added = with_hook(before)
                self.assertTrue(has_hook(added))
                self.assertEqual(with_hook(added), added)
                self.assertEqual(without_hook(added), before)


class Commands(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.folder = Path(holder.name)
        self.settings = self.folder / "settings.json"

    def call(self, *arguments, stdin=""):
        return subprocess.run(
            [sys.executable, "-m", "cpuplumber", *arguments],
            env={**os.environ, "PYTHONPATH": str(SOURCE), "CLAUDE_CONFIG_DIR": str(self.folder)},
            input=stdin,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_the_hook_answers_on_standard_output(self):
        call = json.dumps({"tool_name": "Bash", "tool_input": {"command": "npm test"}})
        result = self.call("hook", "claude-code", stdin=call)
        self.assertIn("--recheck", json.loads(result.stdout)["hookSpecificOutput"]["updatedInput"]["command"])

    def test_the_hook_stays_out_of_the_way_when_it_cannot_read_the_call(self):
        for broken in ("", "nonsense", "[]", '{"tool_name": "Bash", "tool_input": 3}'):
            with self.subTest(broken):
                result = self.call("hook", "claude-code", stdin=broken)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_setup_changes_nothing_until_asked(self):
        result = self.call("setup")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(str(self.settings), result.stdout)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_setup_keeps_the_old_file_and_can_be_undone(self):
        before = '{"model": "x"}'
        self.settings.write_text(before)
        self.assertEqual(self.call("setup", "--apply").returncode, 0)
        self.assertTrue(has_hook(json.loads(self.settings.read_text())))
        backup = self.folder / "settings.json.before-cpuplumber"
        self.assertEqual(backup.read_text(), before)
        self.assertEqual(self.call("setup", "--remove").returncode, 0)
        self.assertEqual(json.loads(self.settings.read_text()), {"model": "x"})

    def test_setup_refuses_settings_it_cannot_read(self):
        self.settings.write_text("{ // a comment\n}")
        result = self.call("setup", "--apply")
        self.assertEqual(result.returncode, 125)
        self.assertEqual(self.settings.read_text(), "{ // a comment\n}")


if __name__ == "__main__":
    unittest.main()
