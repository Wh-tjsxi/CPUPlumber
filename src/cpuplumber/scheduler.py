from __future__ import annotations

import json
import signal
import time
from dataclasses import dataclass
from pathlib import Path

from cpuplumber import learning, machine, planner
from cpuplumber.config import Config, ConfigError, load
from cpuplumber.processes import end_family, snapshot
from cpuplumber.store import LIVE_STATES, Row, Store, Transaction

PLAN_EVERY_S = 1.0
FIRST_SAMPLE_S = 1.0


@dataclass(frozen=True)
class Needs:
    priority: int
    memory_mb: float
    memory_from: str
    cpu: float
    duration_s: float
    time_limit_s: float
    uses: dict[str, int]
    alone: bool


class ConfigFile:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.stamp = self._stamp()
        self.current = load(path)
        self.problem: str | None = None

    def refresh(self) -> Config:
        stamp = self._stamp()
        if stamp != self.stamp:
            self.stamp = stamp
            try:
                self.current = load(self.path)
                self.problem = None
            except ConfigError as error:
                self.problem = str(error)
        return self.current

    def _stamp(self) -> tuple[int, int, int] | None:
        try:
            status = self.path.stat()
        except OSError:
            return None
        return status.st_mtime_ns, status.st_size, status.st_ino


def needs_of(job: Row, transaction: Transaction, config: Config) -> Needs:
    rule = config.rule_for(job["label"])
    learned = learning.estimate(transaction.past_runs(job["command_key"]))
    learned_from = "past runs of this command"
    if learned is None and job["label_given"]:
        learned = learning.estimate(transaction.past_runs_of_label(job["label"]))
        learned_from = "past runs of this label"
        if learned:
            floor = max(learned.memory_mb, config.label_memory_floor_mb)
            learned = learning.Estimate(floor, learned.cpu, learned.duration_s)
    memory_choices = (
        (job["asked_memory_mb"], "--memory"),
        (rule.memory_mb, "a config rule"),
        (learned.memory_mb if learned else None, learned_from),
        (config.memory_mb, "the default, no past runs"),
    )
    memory_mb, memory_from = next(
        (value, source) for value, source in memory_choices if value is not None
    )
    limit = _first(job["asked_time_limit_s"], rule.time_limit_s, config.time_limit_s)
    duration = learned.duration_s if learned else limit or config.duration_s
    return Needs(
        priority=int(_first(job["asked_priority"], rule.priority, config.priority)),
        memory_mb=memory_mb,
        memory_from=memory_from,
        cpu=_first(job["asked_cpu"], rule.cpu, learned.cpu if learned else None, config.cpu),
        duration_s=min(duration, limit) if limit else duration,
        time_limit_s=limit,
        uses={**rule.uses, **json.loads(job["asked_uses"])},
        alone=bool(job["asked_alone"] or rule.alone),
    )


def _first(*values: float | None) -> float:
    return next(value for value in values if value is not None)


def observe(transaction: Transaction, config: Config, now: float) -> planner.Reading | None:
    fresh_s = config.policy.reading_fresh_s
    before = transaction.counters()
    readings = transaction.readings()
    current = _current(transaction, readings, now, fresh_s)
    wait = config.sample_s if current else min(FIRST_SAMPLE_S, config.sample_s)
    if before and 0 <= now - before.at < wait:
        return current
    after = machine.read_counters(now)
    transaction.save_counters(after)
    reading = machine.reading_between(before, after, config.sample_s) if before else None
    if reading is None:
        return current
    transaction.save_reading(reading)
    if planner.under_memory_pressure(reading, config.policy):
        transaction.mark_pressure(now)
    return _current(transaction, [*readings, reading], now, fresh_s)


def _current(
    transaction: Transaction, readings: list[planner.Reading], now: float, fresh_s: float
) -> planner.Reading | None:
    starts = [reading.since for reading in readings if reading.since is not None]
    ended = transaction.ended_since(min(starts)) if starts else []
    return planner.smoothed(planner.without_ended(readings, ended), now, fresh_s)


def advance(store: Store, config: Config, at_once: bool = False) -> None:
    now = time.time()
    with store.transaction() as transaction:
        reading = observe(transaction, config, now)
        planned_at = transaction.shared("planned_at") or 0.0
        if not at_once and 0 <= now - planned_at < PLAN_EVERY_S:
            return
        transaction.share("planned_at", now)
        drop_dead_jobs(transaction, now)
        _take_back_grants(transaction, config, now)
        _plan(transaction, config, reading, now)


def ask_for_plan(transaction: Transaction) -> None:
    transaction.share("planned_at", 0.0)


def must_give_way(
    transaction: Transaction, config: Config, reading: planner.Reading | None, job_id: int, now: float
) -> bool:
    restartable = set(transaction.shared("restartable") or [])
    if job_id not in restartable:
        return False
    running = [_running(job) for job in transaction.jobs("running")]
    stopped_at = transaction.shared("displaced_at") or 0.0
    if planner.job_to_stop(running, restartable, reading, stopped_at, config.policy) != job_id:
        return False
    transaction.share("displaced_at", now)
    return True


def mark_restartable(transaction: Transaction, job_id: int) -> None:
    live = {job["id"] for job in transaction.jobs(*LIVE_STATES)}
    marked = live.intersection(transaction.shared("restartable") or [])
    transaction.share("restartable", sorted(marked | {job_id}))


def drop_dead_jobs(transaction: Transaction, now: float) -> None:
    for job in transaction.jobs(*LIVE_STATES):
        if not transaction.owner_is_gone(job["id"]):
            continue
        if job["state"] == "running":
            end_leftovers(job, grace_s=0.0)
        transaction.update(
            job["id"], state="lost", ended_at=now, reason="its cpuplumber process died"
        )
        transaction.forget_lock(job["id"])


def end_leftovers(job: Row, grace_s: float) -> None:
    known = set(json.loads(job["members"]))
    leader = job["leader"]
    group_is_ours = any(
        process.group == leader and process.identity in known for process in snapshot().values()
    )
    end_family(leader if group_is_ours else None, known, signal.SIGTERM, grace_s)


def _take_back_grants(transaction: Transaction, config: Config, now: float) -> None:
    for job in transaction.jobs("granted"):
        if now - job["granted_at"] > config.waiter_silent_s:
            transaction.update(job["id"], ("granted",), state="waiting", granted_at=None)


def _plan(
    transaction: Transaction, config: Config, reading: planner.Reading | None, now: float
) -> None:
    needs = {}
    requests = []
    for job in transaction.jobs("waiting"):
        if now - job["seen_at"] > config.waiter_silent_s:
            transaction.update(job["id"], reason="its cpuplumber process is not responding")
            continue
        need = needs[job["id"]] = needs_of(job, transaction, config)
        requests.append(
            planner.Request(
                id=job["id"],
                label=job["label"],
                priority=need.priority,
                queued_at=job["queued_at"],
                memory_mb=need.memory_mb,
                cpu=need.cpu,
                duration_s=need.duration_s,
                uses=need.uses,
                alone=need.alone,
            )
        )
    running = [_running(job) for job in transaction.jobs("granted", "running")]
    for decision in planner.plan(now, requests, running, reading, config.policy):
        need = needs[decision.id]
        transaction.update(
            decision.id,
            ("waiting",),
            reason=decision.reason,
            expected_start_at=decision.expected_start_at,
            priority=need.priority,
            reserved_mb=need.memory_mb,
            reserved_cpu=need.cpu,
            expected_s=need.duration_s,
            uses=json.dumps(need.uses),
            alone=need.alone,
        )
        if decision.start:
            transaction.grant(decision, now)


def _running(job: Row) -> planner.Running:
    return planner.Running(
        id=job["id"],
        label=job["label"],
        started_at=job["started_at"] or job["granted_at"],
        memory_mb=job["reserved_mb"],
        cpu=job["reserved_cpu"],
        duration_s=job["expected_s"],
        memory_used_mb=job["used_mb"],
        cpu_used=job["used_cpu"],
        uses=json.loads(job["uses"]),
        alone=bool(job["alone"]),
    )
