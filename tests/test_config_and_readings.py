import tempfile
import time
import tomllib
import unittest
from pathlib import Path

from cpuplumber import machine, processes
from cpuplumber.config import Config, ConfigError, load, parse
from cpuplumber.machine import Counters, reading_between


def read(text):
    return parse(tomllib.loads(text))


class ConfigFile(unittest.TestCase):
    def test_no_file_means_defaults(self):
        self.assertEqual(load(Path("/nonexistent/config.toml")), Config())

    def test_first_matching_rule_wins(self):
        config = read(
            """
            [resources]
            phone = 2
            [[rule]]
            match = "deploy-*"
            priority = 0
            uses = { phone = 1 }
            [[rule]]
            match = "*"
            priority = 7
            """
        )
        self.assertEqual(config.rule_for("deploy-web").priority, 0)
        self.assertEqual(config.rule_for("deploy-web").uses, {"phone": 1})
        self.assertEqual(config.rule_for("lint").priority, 7)

    def test_mistakes_are_refused_with_the_name_of_the_value(self):
        mistakes = {
            "[machine]\ncpu_idle_flor_pct = 3": "cpu_idle_flor_pct",
            "[machine]\ncpu_idle_floor_pct = 120": "cpu_idle_floor_pct",
            "[machine]\nmemory_free_floor_pct = nan": "memory_free_floor_pct",
            "[defaults]\npriority = 2.5": "priority",
            "[defaults]\nmemory_mb = true": "memory_mb",
            "[resources]\nphone = 0": "phone",
            "[[rule]]\npriority = 1": "match",
            '[[rule]]\nmatch = "a"\nuses = { phone = 1 }': "phone",
            "[queeu]\naging_s = 1": "queeu",
        }
        for text, named in mistakes.items():
            with self.subTest(text=text), self.assertRaisesRegex(ConfigError, named):
                read(text)

    def test_the_readme_example_is_valid(self):
        readme = (Path(__file__).parent.parent / "README.md").read_text()
        example = readme.split("```toml\n")[1].split("```")[0]
        self.assertTrue(read(example).rules)


def counters(at, total, idle, swapped=0.0):
    return Counters(at, total, idle, swapped, 50.0, 16000.0, 8)


class Readings(unittest.TestCase):
    def test_rates_come_from_the_difference(self):
        result = reading_between(counters(0, 1000, 500), counters(5, 2000, 750, 50 * 1024**2), 5)
        self.assertEqual((result.cpu_idle_pct, result.swap_out_mb_per_s), (25, 10))

    def test_a_gap_from_sleep_a_clock_set_back_or_a_wrapped_counter_gives_no_reading(self):
        before = counters(100, 1000, 500)
        for after in (counters(900, 9000, 600), counters(90, 2000, 600), counters(105, 10, 5)):
            self.assertIsNone(reading_between(before, after, 5))

    def test_this_machine_can_be_read(self):
        first = machine.read_counters(time.time())
        result, deadline = None, time.monotonic() + 5
        while result is None and time.monotonic() < deadline:
            time.sleep(0.3)
            result = reading_between(first, machine.read_counters(time.time()), 5)
        self.assertIsNotNone(result)
        self.assertTrue(0 <= result.cpu_idle_pct <= 100)
        self.assertTrue(0 < result.memory_free_pct <= 100)
        self.assertGreater(result.memory_total_mb, 256)

    def test_linux_files(self):
        with tempfile.TemporaryDirectory() as folder:
            proc = Path(folder)
            (proc / "stat").write_text("cpu  100 0 50 800 50 0 0 0 0 0\ncpu0 1 1 1 1\n")
            (proc / "meminfo").write_text("MemTotal: 8192000 kB\nMemAvailable: 2048000 kB\n")
            (proc / "vmstat").write_text("pswpin 3\npswpout 7\n")
            result = machine._linux_counters(1.0, proc)
        self.assertEqual((result.cpu_total, result.cpu_idle), (1000, 850))
        self.assertEqual((result.memory_free_pct, result.memory_total_mb), (25, 8000))

    def test_linux_process_file_with_spaces_in_the_name(self):
        with tempfile.TemporaryDirectory() as folder:
            proc = Path(folder)
            (proc / "sys/kernel/random").mkdir(parents=True)
            (proc / "sys/kernel/random/boot_id").write_text("boot\n")
            (proc / "42").mkdir()
            fields = ["S", "7", "42", *["0"] * 8, "200", "100", *["0"] * 6, "555", "0", "10"]
            (proc / "42" / "stat").write_text(f"42 (a b) c) {' '.join(fields)}\n")
            [process] = processes._from_proc(proc)
        self.assertEqual((process.pid, process.parent, process.group), (42, 7, 42))
        self.assertEqual(process.identity, "42@555/boot")


if __name__ == "__main__":
    unittest.main()
