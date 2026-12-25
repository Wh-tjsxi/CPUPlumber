import unittest

from cpuplumber.crowding import Sample, judge


def sample(idle=50.0, own=1.0, seconds=5.0, swapping=False):
    return Sample(
        seconds=seconds, cores=10, cpu_idle_pct=idle, own_cpu=own, swapping=swapping
    )


class Crowding(unittest.TestCase):
    def test_nothing_seen_gives_no_judgement(self):
        self.assertIsNone(judge([]))

    def test_a_machine_with_idle_cpu_is_not_crowded(self):
        self.assertFalse(judge([sample(idle=40)]).crowded)

    def test_a_job_that_fills_the_cpu_by_itself_is_not_crowded(self):
        self.assertFalse(judge([sample(idle=0, own=9.5)]).crowded)

    def test_a_job_alone_on_a_full_machine_is_not_told_there_was_room(self):
        self.assertIn("no other program crowded", judge([sample(idle=0, own=9.5)]).describe())

    def test_unseen_children_count_as_the_jobs_own_use(self):
        self.assertTrue(judge([sample(idle=0, own=2)]).crowded)
        self.assertFalse(judge([sample(idle=0, own=2)], unseen_own_cpu=7).crowded)

    def test_a_full_cpu_shared_with_others_is_crowded(self):
        crowding = judge([sample(idle=0, own=2)])
        self.assertTrue(crowding.crowded)
        self.assertIn("other programs using 8.0 of 10 cores", crowding.describe())

    def test_a_short_burst_in_a_long_run_is_not_crowded(self):
        self.assertFalse(judge([sample(idle=0, seconds=5), sample(seconds=95)]).crowded)

    def test_the_share_counts_seconds_not_samples(self):
        self.assertTrue(judge([sample(idle=0, seconds=30), *[sample(seconds=1)] * 9]).crowded)

    def test_swapping_is_crowded_even_with_idle_cpu(self):
        crowding = judge([sample(swapping=True)])
        self.assertTrue(crowding.crowded)
        self.assertIn("swapping", crowding.describe())

    def test_a_late_own_reading_never_makes_others_negative(self):
        self.assertEqual(sample(idle=90, own=4).others_cpu, 0.0)


if __name__ == "__main__":
    unittest.main()
