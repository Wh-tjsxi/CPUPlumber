import random
import time
import unittest
from dataclasses import replace

from cpuplumber.planner import (
    Ended,
    Policy,
    Reading,
    Request,
    Running,
    effective_priority,
    job_to_stop,
    plan,
    smoothed,
    without_ended,
)

NOW = 1_000_000.0
SEEDS = range(400)


def reading(memory_free=75.0, idle=90.0, swap=0.0, total=16000.0, cores=10, at=NOW):
    return Reading(at, idle, memory_free, swap, total, cores)


def request(job_id, memory=1000.0, cpu=0.0, priority=5, waited=0.0, duration=600.0, **rest):
    return Request(job_id, f"job{job_id}", priority, NOW - waited, memory, cpu, duration, **rest)


def running(job_id, memory=1000.0, cpu=0.0, ends_in=300.0, used=None, **rest):
    return Running(
        job_id, f"job{job_id}", NOW - 100, memory, cpu, 100 + ends_in, used, None, **rest
    )


def started(decisions):
    return [decision.id for decision in decisions if decision.start]


def reason_of(decisions, job_id):
    return next(decision.reason for decision in decisions if decision.id == job_id)


class Scenarios(unittest.TestCase):
    def test_starts_jobs_until_the_room_is_used(self):
        jobs = [request(i, memory=3000) for i in range(1, 5)]
        self.assertEqual(started(plan(NOW, jobs, [], reading(), Policy())), [1, 2])

    def test_room_excludes_what_running_jobs_reserved_but_do_not_use_yet(self):
        jobs = [request(1, memory=3000)]
        busy = [running(9, memory=6000, used=500.0)]
        decisions = plan(NOW, jobs, busy, reading(), Policy())
        self.assertEqual(started(decisions), [])
        self.assertIn("needs 3000 MB, room for 2500 MB", reason_of(decisions, 1))

    def test_a_job_newer_than_the_reading_still_owes_its_whole_reservation(self):
        fresh = replace(running(9, memory=6000, used=6000.0), started_at=NOW)
        old_reading = reading(at=NOW - 3)
        decisions = plan(NOW, [request(1, memory=3000)], [fresh], old_reading, Policy())
        self.assertEqual(started(decisions), [])

    def busy_jobs(self, count, cpu=4.0):
        return [
            replace(running(90 + i, cpu=cpu, used=1000.0), cpu_used=cpu) for i in range(count)
        ]

    def test_jobs_share_the_cpu(self):
        jobs = [request(i, cpu=4.0) for i in range(1, 5)]
        decisions = plan(NOW, jobs, [], reading(idle=80), Policy())
        self.assertEqual(started(decisions), [1, 2])
        self.assertIn("needs 4.0 cores, room for 3.0", reason_of(decisions, 3))

    def test_a_job_starts_beside_one_that_uses_its_cores(self):
        decisions = plan(NOW, [request(1, cpu=4.0)], self.busy_jobs(1), reading(idle=40), Policy())
        self.assertEqual(started(decisions), [1])

    def test_the_load_of_our_own_jobs_is_not_below_the_floor(self):
        jobs, busy = [request(1, cpu=1.0), request(2, cpu=4.0)], self.busy_jobs(2)
        decisions = plan(NOW, jobs, busy, reading(idle=5), Policy())
        self.assertEqual(started(decisions), [1])
        self.assertIn("cores", reason_of(decisions, 2))

    def test_other_programs_count_in_full(self):
        decisions = plan(NOW, [request(1, cpu=4.0)], self.busy_jobs(1), reading(idle=10), Policy())
        self.assertEqual(started(decisions), [])

    def test_memory_is_not_shared(self):
        jobs = [request(i, memory=5000, cpu=1.0) for i in (1, 2)]
        self.assertEqual(started(plan(NOW, jobs, [], reading(idle=80), Policy())), [1])

    def test_a_small_job_passes_a_blocked_big_one_when_it_ends_in_time(self):
        jobs = [request(1, memory=7000), request(2, memory=1000, duration=200)]
        decisions = plan(NOW, jobs, [running(9, memory=6000, used=0.0)], reading(), Policy())
        self.assertEqual(started(decisions), [2])

    def test_a_small_job_waits_when_it_would_delay_the_big_one(self):
        jobs = [request(1, memory=7500), request(2, memory=1000, duration=900)]
        decisions = plan(NOW, jobs, [running(9, memory=6000, used=0.0)], reading(), Policy())
        self.assertEqual(started(decisions), [])
        self.assertIn("would delay job 1", reason_of(decisions, 2))

    def test_a_second_blocked_job_is_protected_as_well_as_the_first(self):
        busy = [running(9, memory=6000, used=0.0, ends_in=300)]
        jobs = [
            request(1, memory=7900, duration=100),
            request(2, memory=7900, duration=100),
            request(3, memory=1000, duration=450),
        ]
        decisions = plan(NOW, jobs, busy, reading(), Policy())
        self.assertEqual(started(decisions), [])

    def test_short_estimates_do_not_pass_a_job_that_waited_long(self):
        busy = [running(9, memory=6000, used=0.0)]
        small = request(2, memory=1000, duration=10)
        for waited, expected in ((0, [2]), (5000, [])):
            big = request(1, memory=7500, waited=waited, priority=0)
            self.assertEqual(started(plan(NOW, [big, small], busy, reading(), Policy())), expected)

    def test_a_job_too_big_for_the_room_starts_when_nothing_else_runs(self):
        decisions = plan(NOW, [request(1, memory=90000)], [], reading(), Policy())
        self.assertEqual(started(decisions), [1])

    def test_nothing_starts_on_a_machine_without_room_or_without_a_reading(self):
        cases = {
            "memory free": reading(memory_free=24),
            "swapping": reading(swap=50),
            "CPU idle": reading(idle=10),
            "no fresh reading": None,
        }
        for words, state in cases.items():
            decisions = plan(NOW, [request(1, memory=1)], [], state, Policy())
            self.assertEqual(started(decisions), [])
            self.assertIn(words, reason_of(decisions, 1))

    def test_limited_resource_is_handed_out_by_count(self):
        policy = Policy(resources={"phone": 2})
        jobs = [request(i, memory=1, uses={"phone": 1}) for i in range(1, 5)]
        decisions = plan(NOW, jobs, [running(9, memory=1, uses={"phone": 1})], reading(), policy)
        self.assertEqual(started(decisions), [1])
        self.assertIn("phone is in use", reason_of(decisions, 2))

    def test_a_job_waiting_for_a_resource_does_not_hold_back_unrelated_jobs(self):
        policy = Policy(resources={"phone": 1})
        jobs = [request(1, memory=100, uses={"phone": 1}), request(2, memory=100)]
        busy = [running(9, memory=100, uses={"phone": 1})]
        self.assertEqual(started(plan(NOW, jobs, busy, reading(), policy)), [2])

    def test_alone_waits_for_others_and_keeps_others_out(self):
        jobs = [request(1, memory=1, alone=True)]
        self.assertEqual(started(plan(NOW, jobs, [running(9)], reading(), Policy())), [])
        busy = [running(9, alone=True)]
        self.assertEqual(started(plan(NOW, [request(1, memory=1)], busy, reading(), Policy())), [])

    def test_max_jobs(self):
        jobs = [request(i, memory=1) for i in range(1, 6)]
        self.assertEqual(started(plan(NOW, jobs, [], reading(), Policy(max_jobs=3))), [1, 2, 3])

    def test_urgent_first_then_oldest(self):
        jobs = [
            request(1, waited=10),
            request(2, waited=20),
            request(3, priority=1),
        ]
        order = [decision.id for decision in plan(NOW, jobs, [], reading(), Policy())]
        self.assertEqual(order, [3, 2, 1])

    def test_waiting_raises_priority_to_the_top_and_a_clock_set_back_does_not_matter(self):
        self.assertEqual(effective_priority(request(1, waited=1800), NOW, 900), 3)
        self.assertEqual(effective_priority(request(1, waited=1e7), NOW, 900), 0)
        self.assertEqual(effective_priority(request(1, waited=-500), NOW, 900), 5)

    def test_one_high_reading_among_low_ones_is_not_believed(self):
        readings = [reading(memory_free=value, at=NOW - 9 + i) for i, value in enumerate((30, 31, 80))]
        self.assertEqual(smoothed(readings, NOW, 20).memory_free_pct, 31)

    def test_a_low_latest_reading_wins(self):
        readings = [reading(memory_free=value, at=NOW - 9 + i) for i, value in enumerate((70, 71, 20))]
        self.assertEqual(smoothed(readings, NOW, 20).memory_free_pct, 20)

    def test_cpu_of_a_job_that_ended_is_given_back(self):
        busy = replace(reading(idle=40), since=NOW - 5)
        seen = without_ended([busy], [Ended(NOW - 50, NOW - 1, 5.0)])
        self.assertAlmostEqual(seen[0].cpu_idle_pct, 80)

    def test_an_ended_job_counts_only_for_the_time_the_reading_covers(self):
        busy = replace(reading(idle=40), since=NOW - 5)
        for ended in (Ended(NOW - 60, NOW - 5, 5.0), Ended(NOW + 1, NOW + 9, 5.0)):
            self.assertEqual(without_ended([busy], [ended]), [busy])

    def test_the_load_of_other_programs_still_blocks(self):
        busy = replace(reading(idle=5), since=NOW - 5)
        seen = without_ended([busy], [Ended(NOW - 5, NOW, 1.0)])[0]
        self.assertAlmostEqual(seen.cpu_idle_pct, 15)
        self.assertEqual(started(plan(NOW, [request(1, cpu=1.0)], [], seen, Policy())), [])

    def test_giving_back_never_passes_an_idle_machine(self):
        busy = replace(reading(idle=90), since=NOW - 5)
        self.assertEqual(
            without_ended([busy], [Ended(NOW - 9, NOW, 9.0)])[0].cpu_idle_pct, 100
        )

    def test_a_job_the_reading_saw_only_in_part_owes_the_rest(self):
        half_seen = replace(running(9, cpu=4.0), started_at=NOW - 2, cpu_used=4.0)
        seen = replace(reading(idle=65), since=NOW - 4)
        policy = Policy(cpu_idle_floor_pct=45)
        decisions = plan(NOW, [request(1, cpu=5.0)], [half_seen], seen, policy)
        self.assertEqual(started(decisions), [])
        self.assertIn("room for 4.0", reason_of(decisions, 1))

    def test_old_readings_are_ignored_after_sleep(self):
        self.assertIsNone(smoothed([reading(at=NOW - 3600)], NOW, 20))


class RunningOutOfMemory(unittest.TestCase):
    short = replace(reading(memory_free=10, swap=50), since=NOW - 5)
    jobs = [replace(running(i), started_at=NOW - 100 + i) for i in (1, 2, 3)]

    def stop(self, seen=short, jobs=jobs, restartable=(1, 2), stopped_at=0.0):
        return job_to_stop(jobs, set(restartable), seen, stopped_at, Policy())

    def test_the_newest_restartable_job_is_stopped(self):
        self.assertEqual(self.stop(), 2)
        self.assertIsNone(self.stop(restartable=()))

    def test_low_memory_or_swapping_alone_stops_nothing(self):
        self.assertIsNone(self.stop(seen=reading(memory_free=10)))
        self.assertIsNone(self.stop(seen=reading(memory_free=20, swap=50)))
        self.assertIsNone(self.stop(seen=None))

    def test_the_only_running_job_is_left_alone(self):
        self.assertIsNone(self.stop(jobs=self.jobs[:1]))

    def test_the_next_stop_waits_for_a_reading_that_began_after_the_last(self):
        self.assertIsNone(self.stop(stopped_at=NOW - 3))
        self.assertEqual(self.stop(stopped_at=NOW - 6), 2)


class GeneratedQueue:
    def __init__(self, seed):
        self.seed = seed
        random_ = random.Random(seed)
        self.random = random_
        self.policy = Policy(
            max_jobs=random_.choice([0, 0, 2, 5]), resources={"phone": 1, "gpu": 3}
        )
        self.reading = reading(
            memory_free=random_.uniform(20, 95),
            idle=random_.uniform(20, 100),
            at=NOW - random_.uniform(0, 15),
        )
        self.requests = [self.request(i) for i in range(1, random_.randint(2, 14))]
        self.running = self.valid_running()

    def uses(self):
        roll = self.random.random()
        if roll < 0.15:
            return {"phone": 1}
        if roll < 0.35:
            return {"gpu": self.random.randint(1, 3)}
        return {}

    def request(self, job_id):
        random_ = self.random
        return Request(
            id=job_id,
            label=f"job{job_id}",
            priority=random_.randint(0, 9),
            queued_at=NOW - random_.choice([0, 5, 400, 3000, 20000]),
            memory_mb=random_.choice([10, 200, 1500, 5000, 12000, 40000]),
            cpu=random_.choice([0, 0.5, 1, 4, 30]),
            duration_s=random_.choice([2, 60, 900, 9000]),
            uses=self.uses(),
            alone=random_.random() < 0.1,
        )

    def valid_running(self):
        jobs, free = [], {"phone": 1, "gpu": 3}
        for job_id in range(100, 100 + self.random.randint(0, self.policy.max_jobs or 4)):
            uses = {n: c for n, c in self.uses().items() if free[n] >= c}
            for name, count in uses.items():
                free[name] -= count
            memory = self.random.choice([100, 2000, 6000])
            jobs.append(
                Running(
                    id=job_id,
                    label=f"job{job_id}",
                    started_at=NOW - self.random.choice([0, 50, 5000]),
                    memory_mb=memory,
                    cpu=self.random.choice([0, 1, 3]),
                    duration_s=self.random.choice([10, 600, 6000]),
                    memory_used_mb=self.random.choice([None, 0.0, memory / 2, memory * 2]),
                    cpu_used=self.random.choice([None, 0.0, 1.0]),
                    uses=uses,
                )
            )
        return jobs

    def plan(self, requests=None):
        chosen = self.requests if requests is None else requests
        return plan(NOW, chosen, self.running, self.reading, self.policy)

    def room(self):
        memory = 16000 * (self.reading.memory_free_pct - 25) / 100
        seen_jobs = [job for job in self.running if job.started_at < self.reading.at]
        own = sum(job.cpu_used or 0 for job in seen_jobs)
        cpu = min(10, self.reading.cpu_idle_pct / 10 + own) - 2.5
        for job in self.running:
            memory -= max(
                0, job.memory_mb - ((job.memory_used_mb or 0) if job in seen_jobs else 0)
            )
            cpu -= max(min(job.cpu, 7.5), job.cpu_used or 0) / 2
        return memory, cpu


class Properties(unittest.TestCase):
    def for_all(self, seeds=SEEDS):
        for seed in seeds:
            yield GeneratedQueue(seed)

    def starts_of(self, case):
        by_id = {job.id: job for job in case.requests}
        return [by_id[job_id] for job_id in started(case.plan())]

    def test_starts_never_exceed_the_room(self):
        crowded = 0
        for case in self.for_all():
            memory, cpu = case.room()
            beside = len(case.running)
            for job in self.starts_of(case):
                if beside:
                    crowded += 1
                    self.assertLessEqual(job.memory_mb, memory + 1e-3, f"seed {case.seed}")
                    if job.cpu:
                        self.assertLessEqual(min(job.cpu, 7.5) / 2, cpu + 1e-3, f"seed {case.seed}")
                memory -= job.memory_mb
                cpu -= min(job.cpu, 7.5) / 2
                beside += 1
            if case.policy.max_jobs:
                self.assertLessEqual(beside, case.policy.max_jobs, f"seed {case.seed}")
        self.assertGreater(crowded, 50)

    def test_resources_and_alone_are_respected(self):
        for case in self.for_all():
            starts = self.starts_of(case)
            for name, total in case.policy.resources.items():
                used = sum(job.uses.get(name, 0) for job in [*case.running, *starts])
                self.assertLessEqual(used, total)
            if any(job.alone for job in starts):
                self.assertEqual((len(starts), len(case.running)), (1, 0))

    def test_same_input_same_plan_in_any_listing_order(self):
        for case in self.for_all():
            first = case.plan()
            shuffled = list(case.requests)
            case.random.shuffle(shuffled)
            self.assertEqual(first, case.plan(shuffled))

    def test_every_job_gets_one_decision_and_a_reason_or_a_start(self):
        for case in self.for_all():
            decisions = case.plan()
            self.assertEqual(sorted(d.id for d in decisions), sorted(r.id for r in case.requests))
            for decision in decisions:
                self.assertNotEqual(decision.start, bool(decision.reason))

    def test_later_jobs_never_move_the_slot_of_an_earlier_one(self):
        checked = 0
        for case in self.for_all():
            everyone = case.plan()
            by_id = {job.id: job for job in case.requests}
            ahead = [by_id[decision.id] for decision in everyone]
            for count in range(1, len(ahead)):
                self.assertEqual(case.plan(ahead[:count]), everyone[:count])
                checked += 1
        self.assertGreater(checked, 500)

    def test_a_start_still_leaves_every_earlier_blocked_job_its_slot(self):
        checked = 0
        for case in self.for_all(range(1500)):
            decisions = case.plan()
            if decisions[0].expected_start_at is None:
                continue
            by_id = {job.id: job for job in case.requests}
            for position, blocked in enumerate(decisions):
                if blocked.start:
                    continue
                before = {d.id for d in decisions[:position] if d.start}
                after = [by_id[d.id] for d in decisions[position + 1 :] if d.start]
                now_running = [
                    Running(j.id, j.label, NOW, j.memory_mb, j.cpu, j.duration_s, uses=j.uses, alone=j.alone)
                    for j in [*(by_id[i] for i in sorted(before)), *after]
                    if j.duration_s >= 60
                ]
                if len(now_running) != len(before) + len(after):
                    continue
                ahead = [by_id[d.id] for d in decisions[: position + 1] if not d.start]
                again = plan(NOW, ahead, [*case.running, *now_running], case.reading, case.policy)
                slot = next(d for d in again if d.id == blocked.id).expected_start_at
                self.assertLessEqual(slot, blocked.expected_start_at + 1e-3, f"seed {case.seed}")
                checked += bool(after)
        self.assertGreater(checked, 30)


class SimulatedMachine:
    def __init__(self, seed, lie):
        self.random = random.Random(seed)
        self.lie = lie
        self.now = NOW
        self.policy = Policy(resources={"phone": 1})
        self.waiting, self.active, self.started_at = [], {}, {}
        self.next_id = 1

    def queue(self, **values):
        job = Request(
            id=self.next_id, label="job", queued_at=self.now, **{"priority": 5, "cpu": 0.0, **values}
        )
        self.next_id += 1
        self.waiting.append(job)
        return job.id

    def step(self, seconds):
        self.now += seconds
        self.active = {i: pair for i, pair in self.active.items() if pair[1] > self.now}
        used = sum(job.memory_mb for job, _ in self.active.values())
        state = reading(memory_free=100 * (16000 - used) / 16000, at=self.now, total=16000)
        busy = [
            Running(
                i, "job", self.started_at[i], job.memory_mb, 0.0, job.duration_s,
                job.memory_mb, 0.0, job.uses,
            )
            for i, (job, _) in self.active.items()
        ]
        chosen = set(started(plan(self.now, self.waiting, busy, state, self.policy)))
        for job in self.waiting:
            if job.id in chosen:
                self.started_at[job.id] = self.now
                self.active[job.id] = (job, self.now + job.duration_s * self.lie(self.random))
        self.waiting = [job for job in self.waiting if job.id not in chosen]


class LongQueue(unittest.TestCase):
    def test_a_plan_for_three_hundred_jobs_is_quick(self):
        jobs = [request(i, memory=100 * (i % 70), duration=60 + i) for i in range(1, 301)]
        before = time.process_time()
        plan(NOW, jobs, [running(999)], reading(), Policy())
        self.assertLess(time.process_time() - before, 1.0)


class Starvation(unittest.TestCase):
    def test_a_big_unurgent_job_starts_despite_endless_urgent_small_ones(self):
        for seed in range(3):
            for lie in (lambda r: 1.0, lambda r: r.uniform(0.5, 6.0)):
                machine = SimulatedMachine(seed, lie)
                machine.queue(memory_mb=3000, duration_s=600)
                machine.step(15)
                big = machine.queue(memory_mb=11000, duration_s=600, priority=9)
                limit = NOW + 9 * 900 + 900 + 3600
                while big not in machine.started_at and machine.now < limit:
                    for _ in range(machine.random.randint(0, 2)):
                        machine.queue(
                            memory_mb=machine.random.choice([1000, 3000]),
                            duration_s=machine.random.choice([30, 60, 120]),
                            priority=0,
                        )
                    machine.step(15)
                self.assertIn(big, machine.started_at, f"seed {seed}")
                self.assertGreater(machine.started_at[big], NOW + 600)
                passed = [i for i, at in machine.started_at.items() if at < machine.started_at[big]]
                self.assertGreater(len(passed), 10)

    def test_a_limited_resource_queue_empties(self):
        for seed in range(6):
            machine = SimulatedMachine(seed, lambda r: r.uniform(0.5, 3.0))
            for _ in range(30):
                machine.queue(
                    memory_mb=machine.random.choice([500, 6000, 30000]),
                    duration_s=machine.random.choice([20, 200]),
                    uses=machine.random.choice([{}, {"phone": 1}]),
                )
            for _ in range(3000):
                if not machine.waiting:
                    break
                machine.step(10)
                phones = sum(job.uses.get("phone", 0) for job, _ in machine.active.values())
                self.assertLessEqual(phones, 1)
            self.assertEqual(machine.waiting, [], f"seed {seed}")


if __name__ == "__main__":
    unittest.main()
