from __future__ import annotations

import math
from bisect import bisect_left
from dataclasses import dataclass, field, replace
from statistics import median_low

MEMORY = "memory"
CPU = "cpu"
JOBS = "jobs"
EPSILON = 1e-6
OVERDUE_GRACE_S = 60.0
READINGS_IN_MEDIAN = 3
SHARED_CPU = 0.5


@dataclass(frozen=True)
class Reading:
    at: float
    cpu_idle_pct: float
    memory_free_pct: float
    swap_out_mb_per_s: float
    memory_total_mb: float
    cores: int
    since: float | None = None

    def share_seen(self, started_at: float, ended_at: float = math.inf) -> float:
        if self.since is None or self.since >= self.at:
            return 0.0 if started_at >= self.at else 1.0
        seen_s = min(ended_at, self.at) - max(started_at, self.since)
        return max(0.0, seen_s) / (self.at - self.since)


@dataclass(frozen=True)
class Ended:
    started_at: float
    ended_at: float
    cpu: float


@dataclass(frozen=True)
class Policy:
    cpu_idle_floor_pct: float = 25.0
    memory_free_floor_pct: float = 25.0
    max_swap_out_mb_per_s: float = 1.6
    reading_fresh_s: float = 20.0
    max_jobs: int = 0
    aging_s: float = 900.0
    resources: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Request:
    id: int
    label: str
    priority: int
    queued_at: float
    memory_mb: float
    cpu: float
    duration_s: float
    uses: dict[str, int] = field(default_factory=dict)
    alone: bool = False


@dataclass(frozen=True)
class Running:
    id: int
    label: str
    started_at: float
    memory_mb: float
    cpu: float
    duration_s: float
    memory_used_mb: float | None = None
    cpu_used: float | None = None
    uses: dict[str, int] = field(default_factory=dict)
    alone: bool = False


@dataclass(frozen=True)
class Decision:
    id: int
    start: bool
    reason: str
    expected_start_at: float | None = None


@dataclass(frozen=True)
class _Slot:
    id: int
    label: str
    start: float
    end: float
    demand: dict[str, float]
    alone: bool


@dataclass
class _Step:
    start: float
    room: dict[str, float]
    jobs: int
    alone: bool


def effective_priority(request: Request, now: float, aging_s: float) -> int:
    levels_gained = int(max(0.0, now - request.queued_at) // aging_s)
    return max(0, request.priority - levels_gained)


def without_ended(readings: list[Reading], ended: list[Ended]) -> list[Reading]:
    return [_give_back(reading, ended) for reading in readings]


def _give_back(reading: Reading, ended: list[Ended]) -> Reading:
    if reading.since is None:
        return reading
    cores = sum(job.cpu * reading.share_seen(job.started_at, job.ended_at) for job in ended)
    return _with_cores_back(reading, cores)


def _without_running(reading: Reading, running: list[Running]) -> Reading:
    cores = sum((job.cpu_used or 0.0) * reading.share_seen(job.started_at) for job in running)
    return _with_cores_back(reading, cores)


def _with_cores_back(reading: Reading, cores: float) -> Reading:
    if cores <= 0:
        return reading
    idle = min(100.0, reading.cpu_idle_pct + 100 * cores / reading.cores)
    return replace(reading, cpu_idle_pct=idle)


def smoothed(readings: list[Reading], now: float, fresh_s: float) -> Reading | None:
    recent = sorted((r for r in readings if abs(now - r.at) <= fresh_s), key=lambda r: r.at)
    if not recent:
        return None
    recent = recent[-READINGS_IN_MEDIAN:]
    latest = recent[-1]
    return Reading(
        at=latest.at,
        cpu_idle_pct=min(latest.cpu_idle_pct, median_low(r.cpu_idle_pct for r in recent)),
        memory_free_pct=min(
            latest.memory_free_pct, median_low(r.memory_free_pct for r in recent)
        ),
        swap_out_mb_per_s=latest.swap_out_mb_per_s,
        memory_total_mb=latest.memory_total_mb,
        cores=latest.cores,
        since=latest.since,
    )


def under_memory_pressure(reading: Reading, policy: Policy) -> bool:
    return (
        reading.memory_free_pct < policy.memory_free_floor_pct
        or reading.swap_out_mb_per_s > policy.max_swap_out_mb_per_s
    )


def job_to_stop(
    running: list[Running],
    restartable: set[int],
    reading: Reading | None,
    stopped_at: float,
    policy: Policy,
) -> int | None:
    if reading is None or len(running) < 2:
        return None
    began = reading.at if reading.since is None else reading.since
    danger = (
        reading.memory_free_pct < policy.memory_free_floor_pct / 2
        and reading.swap_out_mb_per_s > policy.max_swap_out_mb_per_s
    )
    if not danger or began < stopped_at:
        return None
    candidates = [job for job in running if job.id in restartable]
    return max(candidates, key=lambda job: (job.started_at, job.id)).id if candidates else None


def blocked_machine_reason(reading: Reading | None, policy: Policy) -> str | None:
    if reading is None:
        return "no fresh reading of the machine yet"
    if reading.memory_free_pct < policy.memory_free_floor_pct:
        return (
            f"memory free is {reading.memory_free_pct:.0f}%, "
            f"under the {policy.memory_free_floor_pct:.0f}% floor"
        )
    if reading.swap_out_mb_per_s > policy.max_swap_out_mb_per_s:
        return f"the machine is swapping out {reading.swap_out_mb_per_s:.1f} MB/s"
    if reading.cpu_idle_pct < policy.cpu_idle_floor_pct:
        return (
            f"CPU idle is {reading.cpu_idle_pct:.0f}% without queued jobs, "
            f"under the {policy.cpu_idle_floor_pct:.0f}% floor"
        )
    return None


def plan(
    now: float,
    requests: list[Request],
    running: list[Running],
    reading: Reading | None,
    policy: Policy,
) -> list[Decision]:
    ordered = sorted(
        requests,
        key=lambda r: (effective_priority(r, now, policy.aging_s), r.queued_at, r.id),
    )
    reading = reading and _without_running(reading, running)
    machine_reason = blocked_machine_reason(reading, policy)
    if machine_reason is not None or reading is None:
        return [Decision(r.id, False, machine_reason or "") for r in ordered]
    timeline = _Timeline(now, running, reading, policy)
    return [timeline.place(request) for request in ordered]


class _Timeline:
    def __init__(
        self, now: float, running: list[Running], reading: Reading, policy: Policy
    ) -> None:
        self.now = now
        self.policy = policy
        self.most_cpu = reading.cores * (100 - policy.cpu_idle_floor_pct) / 100
        self.active = [self._running_slot(job) for job in running]
        self.promised: list[_Slot] = []
        self.owes_aged_job = False
        self.jobs_beside = len(running)
        self.room = self._room_now(running, reading)
        self.steps = self._steps_as_running_jobs_end()

    def place(self, request: Request) -> Decision:
        for name, count in request.uses.items():
            if count > self.policy.resources.get(name, 0):
                return Decision(request.id, False, f"resource {name} has fewer than {count} units")
        demand = self._demand(request)
        start = self._earliest_start(request, demand)
        reason = "" if start <= self.now else self._reason(request, demand)
        if start > self.now and self.now - request.queued_at >= self.policy.aging_s:
            self.owes_aged_job = True
        end = start + _duration(request)
        starts_now = start <= self.now
        alone = request.alone or (not starts_now and self._needs_an_empty_machine(demand, start, end))
        self._promise(_Slot(request.id, request.label, start, end, demand, alone))
        if starts_now:
            _add(self.room, demand, -1)
            self.jobs_beside += 1
        return Decision(request.id, starts_now, reason, start)

    def _needs_an_empty_machine(
        self, demand: dict[str, float], start: float, end: float
    ) -> bool:
        return any(
            _short_of(demand, step.room) for step in self.steps if start <= step.start < end
        )

    def _steps_as_running_jobs_end(self) -> list[_Step]:
        steps = []
        for moment in sorted({self.now} | {slot.end for slot in self.active}):
            room = dict(self.room)
            for slot in self.active:
                if slot.end <= moment:
                    _add(room, slot.demand, 1)
            left = [slot for slot in self.active if slot.end > moment]
            steps.append(_Step(moment, room, len(left), any(slot.alone for slot in left)))
        return steps

    def _earliest_start(self, request: Request, demand: dict[str, float]) -> float:
        first = 0
        while True:
            blocked = self._first_blocked_step(request, demand, first)
            if blocked is None:
                return self.steps[first].start
            first = 1 if first == 0 and self.owes_aged_job else blocked + 1

    def _first_blocked_step(
        self, request: Request, demand: dict[str, float], first: int
    ) -> int | None:
        for_good = first == 0 and self.owes_aged_job
        end = math.inf if for_good else self.steps[first].start + _duration(request)
        for index in range(first, len(self.steps)):
            step = self.steps[index]
            if step.start >= end:
                return None
            if step.jobs == 0:
                continue
            if request.alone or step.alone or _short_of(demand, step.room):
                return index
        return None

    def _promise(self, slot: _Slot) -> None:
        self.promised.append(slot)
        self._split_at(slot.start)
        self._split_at(slot.end)
        for step in self.steps:
            if slot.start <= step.start < slot.end:
                _add(step.room, slot.demand, -1)
                step.jobs += 1
                step.alone = step.alone or slot.alone

    def _split_at(self, moment: float) -> None:
        after = bisect_left(self.steps, moment, key=lambda step: step.start)
        if after < len(self.steps) and self.steps[after].start == moment:
            return
        before = self.steps[after - 1]
        self.steps.insert(after, _Step(moment, dict(before.room), before.jobs, before.alone))

    def _running_slot(self, job: Running) -> _Slot:
        demand = {
            MEMORY: max(job.memory_mb, job.memory_used_mb or 0.0),
            CPU: max(min(job.cpu, self.most_cpu), job.cpu_used or 0.0) * SHARED_CPU,
            JOBS: 1.0,
            **{_resource(name): float(count) for name, count in job.uses.items()},
        }
        end = max(job.started_at + job.duration_s, self.now + OVERDUE_GRACE_S)
        return _Slot(job.id, job.label, self.now, end, demand, job.alone)

    def _room_now(self, running: list[Running], reading: Reading) -> dict[str, float]:
        memory_above_floor = (
            reading.memory_total_mb
            * (reading.memory_free_pct - self.policy.memory_free_floor_pct)
            / 100
        )
        cpu_above_floor = (
            reading.cores * (reading.cpu_idle_pct - self.policy.cpu_idle_floor_pct) / 100
        )
        for job, slot in zip(running, self.active, strict=False):
            unseen = job.started_at >= reading.at
            memory_used = 0.0 if unseen else job.memory_used_mb or 0.0
            memory_above_floor -= max(0.0, slot.demand[MEMORY] - memory_used)
            cpu_above_floor -= slot.demand[CPU]
        room = {
            MEMORY: memory_above_floor,
            CPU: cpu_above_floor,
            JOBS: float(self.policy.max_jobs or math.inf) - len(running),
        }
        for name, total in self.policy.resources.items():
            in_use = sum(job.uses.get(name, 0) for job in running)
            room[_resource(name)] = float(total - in_use)
        return room

    def _demand(self, request: Request) -> dict[str, float]:
        return {
            MEMORY: request.memory_mb,
            CPU: min(request.cpu, self.most_cpu) * SHARED_CPU,
            JOBS: 1.0,
            **{_resource(name): float(count) for name, count in request.uses.items()},
        }

    def _reason(self, request: Request, demand: dict[str, float]) -> str:
        if request.alone and self.jobs_beside:
            return "waits to run alone"
        sole = next((slot for slot in self.active if slot.alone), None)
        if sole:
            return f"job {sole.id} ({sole.label}) runs alone"
        lacking = _short_of(demand, self.room)
        if lacking and self.jobs_beside:
            return "; ".join(_shortage(n, demand[n], self.room[n]) for n in lacking)
        ahead = self._held_up_by(request, demand)
        return f"would delay job {ahead.id} ({ahead.label}), which is ahead"

    def _held_up_by(self, request: Request, demand: dict[str, float]) -> _Slot:
        step = self.steps[self._first_blocked_step(request, demand, 0) or 0]
        beside = [slot for slot in self.promised if slot.start <= step.start < slot.end]
        short = _short_of(demand, step.room)
        for slot in beside:
            if slot.alone or request.alone or any(slot.demand.get(name) for name in short):
                return slot
        return self.promised[0]


def _duration(request: Request) -> float:
    return max(request.duration_s, 1.0)


def _add(room: dict[str, float], demand: dict[str, float], sign: int) -> None:
    for name, amount in demand.items():
        room[name] = room.get(name, 0.0) + sign * amount


def _short_of(demand: dict[str, float], room: dict[str, float]) -> list[str]:
    return [
        name
        for name, amount in demand.items()
        if amount > 0 and amount > room.get(name, 0.0) + EPSILON
    ]


def _resource(name: str) -> str:
    return f"resource:{name}"


def _shortage(name: str, amount: float, room: float) -> str:
    room = max(0.0, room)
    if name == MEMORY:
        return f"needs {amount:.0f} MB, room for {room:.0f} MB"
    if name == CPU:
        return f"needs {amount / SHARED_CPU:.1f} cores, room for {room / SHARED_CPU:.1f}"
    if name == JOBS:
        return "max_jobs are running"
    return f"{name.removeprefix('resource:')} is in use"
