import random
import unittest

from cpuplumber.learning import PastRun, estimate, margin_pct


def past(peak=1000.0, code=0, state="done", reserved=1000.0, cpu=1.0, took=60.0, pressure=False):
    return PastRun(state, code, reserved, peak, cpu, took, pressure)


class Learning(unittest.TestCase):
    def test_no_successful_run_gives_no_estimate(self):
        self.assertIsNone(estimate([]))
        self.assertIsNone(estimate([past(code=1), past(state="timed_out", code=143)]))

    def test_size_is_the_largest_recent_peak_plus_a_margin(self):
        runs = [past(peak=9000), past(peak=1000), past(peak=2000), past(peak=1500)]
        self.assertEqual(estimate(runs).memory_mb, 2400)

    def test_quick_failures_do_not_hide_the_true_size(self):
        runs = [past(peak=4000), *[past(peak=5, code=1, took=0.1) for _ in range(6)]]
        self.assertEqual(estimate(runs).memory_mb, 4800)
        self.assertEqual(estimate(runs).duration_s, 60)

    def test_a_kill_or_memory_pressure_raises_the_margin_up_to_a_cap(self):
        self.assertEqual(margin_pct([past(code=137)]), 140)
        self.assertEqual(margin_pct([past(pressure=True)]), 140)
        self.assertEqual(margin_pct([past(code=137)] * 9), 160)

    def test_ending_a_job_on_purpose_does_not_raise_the_margin(self):
        self.assertEqual(margin_pct([past(code=137, state="timed_out")]), 120)
        self.assertEqual(margin_pct([past(code=137, state="cancelled")]), 120)

    def test_five_clean_runs_lower_the_margin_down_to_a_floor(self):
        clean = past(peak=800)
        self.assertEqual(margin_pct([clean] * 4), 120)
        self.assertEqual(margin_pct([clean] * 5), 110)
        self.assertEqual(margin_pct([clean] * 50), 110)

    def test_estimates_stay_in_bounds_for_generated_histories(self):
        for seed in range(300):
            chance = random.Random(seed)
            runs = [
                past(
                    peak=chance.uniform(0, 9000),
                    code=chance.choice([0, 0, 0, 1, 137]),
                    reserved=chance.uniform(0, 9000),
                    cpu=chance.uniform(0, 8),
                    pressure=chance.random() < 0.1,
                )
                for _ in range(chance.randint(1, 20))
            ]
            self.assertIn(margin_pct(runs), range(110, 161))
            if guess := estimate(runs):
                self.assertGreaterEqual(guess.memory_mb, runs[-1].peak_mb * 1.1 - 1e-6)
                self.assertLessEqual(guess.memory_mb, max(64, 1.6 * max(r.peak_mb for r in runs)))


if __name__ == "__main__":
    unittest.main()
