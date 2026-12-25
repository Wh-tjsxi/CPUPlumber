from __future__ import annotations

import hashlib
import json
import os
import select
import shutil
import signal
import sqlite3
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import NoReturn

from cpuplumber.config import Config, ConfigError, check_uses
from cpuplumber.crowding import Crowding, Sample, judge
from cpuplumber.machine import read_counters, reading_between
from cpuplumber.processes import end_family, family, send_signal, snapshot
from cpuplumber.scheduler import (
    ConfigFile,
    Needs,
    advance,
    ask_for_plan,
    end_leftovers,
    mark_restartable,
    must_give_way,
    needs_of,
    observe,
)
from cpuplumber.store import Row, Store

INSIDE_JOB = "CPUPLUMBER_JOB"
CHECK_EVERY_S = 0.5
RUNNING_CHECK_EVERY_S = 1.0
TELL_AFTER_S = 2.0
TELL_EVERY_S = 60.0
SEEN_EVERY_S = 5.0
STORE_PATIENCE_S = 60.0
TIMED_OUT_CODE = 124
QUEUE_ERROR_CODE = 125
CANNOT_RUN_CODE = 126
NOT_FOUND_CODE = 127
OVER_MEMORY_CODE = 137
MOST_RESTARTS = 3
PASSED_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)
GO = b"g"
ENDINGS = {
    "cancelled": "cancelled; ending it",
    "displaced": "stopped because memory ran out; it goes back into the queue",
}


@dataclass(frozen=True)
class Order:
    command: list[str]
    label: str | None = None
    priority: int | None = None
    memory_mb: float | None = None
    cpu: float | None = None
    time_limit_s: float | None = None
    uses: dict[str, int] = field(default_factory=dict)
    alone: bool = False
    quiet: bool = False
    memory_limit_mb: float | None = None
    recheck: bool = False
    restartable: bool = False
    on_queued: Callable[[int], None] | None = None


@dataclass(frozen=True)
class Outcome:
    code: int
    failed_by_itself: bool = False
    crowding: Crowding | None = None
    displaced: bool = False

    @property
    def suspect(self) -> bool:
        return self.failed_by_itself and self.crowding is not None and self.crowding.crowded


class Cancelled(Exception):
    pass


class Signalled(Exception):
    def __init__(self, number: int) -> None:
        self.number = number


class Signals:
    def __init__(self) -> None:
        self.received: list[int] = []
        self.reader, self.writer = os.pipe()
        os.set_blocking(self.reader, False)
        os.set_blocking(self.writer, False)
        for number in PASSED_SIGNALS:
            if signal.getsignal(number) != signal.SIG_IGN:
                signal.signal(number, lambda caught, _: self.received.append(caught))
        signal.signal(signal.SIGCHLD, lambda *_: None)
        signal.set_wakeup_fd(self.writer, warn_on_full_buffer=False)

    def wait(self, seconds: float) -> None:
        if select.select([self.reader], [], [], max(0.0, seconds))[0]:
            os.read(self.reader, 4096)

    def take(self) -> list[int]:
        taken, self.received = self.received, []
        return taken


def run(order: Order, store: Store, config_file: ConfigFile) -> int:
    if outer := job_around_us(store):
        return _run_in_place(order, outer)
    if shutil.which(order.command[0]) is None:
        exists = os.path.exists(order.command[0])
        print(f"cpuplumber: cannot run {order.command[0]}", file=sys.stderr)
        return CANNOT_RUN_CODE if exists else NOT_FOUND_CODE
    check_uses(order.uses, config_file.current.policy.resources)
    signals = Signals()
    first = _run_until_it_ends(order, store, config_file, signals)
    if not (order.recheck and first.suspect):
        return first.code
    again = _run_until_it_ends(replace(order, alone=True), store, config_file, signals)
    if again.code == 0 and not order.quiet:
        print(
            "cpuplumber: passed when run alone: the first failure did not repeat, so suspect "
            "the busy machine or a flaky test before the code",
            file=sys.stderr,
        )
    return again.code


def _run_until_it_ends(
    order: Order, store: Store, config_file: ConfigFile, signals: Signals
) -> Outcome:
    queued_at = time.time()
    for restarts in range(MOST_RESTARTS + 1):
        may_stop = order.restartable and restarts < MOST_RESTARTS
        attempt = replace(order, restartable=may_stop)
        outcome = _queue_and_run(attempt, store, config_file, signals, queued_at)
        if not outcome.displaced:
            break
    return outcome


def _queue_and_run(
    order: Order, store: Store, config_file: ConfigFile, signals: Signals, queued_at: float
) -> Outcome:
    label = order.label or Path(order.command[0]).name
    now = time.time()
    with store.transaction() as transaction:
        job_id, _lock = transaction.add(
            {
                "label": label,
                "label_given": order.label is not None,
                "command_key": command_key(label, order.command),
                "asked_priority": order.priority,
                "asked_memory_mb": order.memory_mb,
                "asked_cpu": order.cpu,
                "asked_time_limit_s": order.time_limit_s,
                "asked_uses": json.dumps(order.uses),
                "asked_alone": order.alone,
                "queued_at": queued_at,
                "seen_at": now,
            }
        )
        if order.restartable:
            mark_restartable(transaction, job_id)
        ask_for_plan(transaction)
    if order.on_queued:
        order.on_queued(job_id)
    waiter = _Waiter(job_id, label, order.quiet, store, config_file, signals)
    try:
        needs = waiter.wait_for_grant()
    except Signalled as stopped:
        return Outcome(128 + stopped.number)
    except Cancelled:
        waiter.say("cancelled before it started")
        return Outcome(QUEUE_ERROR_CODE)
    waiter.say(
        f"started: reserved {needs.memory_mb:.0f} MB ({needs.memory_from}) "
        f"and {needs.cpu:.1f} cores"
    )
    return _Supervisor(waiter, order, needs).run()


def command_key(label: str, command: list[str]) -> str:
    text = json.dumps([label, command])
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def job_around_us(store: Store) -> Row | None:
    outer = os.environ.get(INSIDE_JOB, "")
    if not outer.isdigit():
        return None
    with store.transaction() as transaction:
        job = transaction.job(int(outer))
    return job if job and job["state"] == "running" else None


def _run_in_place(order: Order, outer: Row) -> int:
    held = json.loads(outer["uses"])
    if missing := [name for name, count in order.uses.items() if held.get(name, 0) < count]:
        raise ConfigError(
            f"job {outer['id']} runs this command but does not hold {', '.join(missing)}; "
            "add --use to the outer job"
        )
    _become(order.command)


class _Waiter:
    def __init__(
        self,
        job_id: int,
        label: str,
        quiet: bool,
        store: Store,
        config_file: ConfigFile,
        signals: Signals,
    ) -> None:
        self.job_id = job_id
        self.label = label
        self.quiet = quiet
        self.store = store
        self.config_file = config_file
        self.signals = signals

    def say(self, text: str) -> None:
        if self.quiet:
            return
        try:
            print(f"cpuplumber: job {self.job_id} ({self.label}) {text}", file=sys.stderr, flush=True)
        except OSError:
            self.quiet = True

    def wait_for_grant(self) -> Needs:
        queued_at = time.time()
        seen_at = queued_at
        tell_at = time.monotonic() + TELL_AFTER_S
        told = ""
        warned = False
        broken_since: float | None = None
        config_problem: str | None = None
        while True:
            if received := self.signals.take():
                self._withdraw()
                raise Signalled(received[0])
            now = time.time()
            config = self.config_file.refresh()
            if self.config_file.problem != config_problem:
                config_problem = self.config_file.problem
                self.say(f"keeps the last good config: {config_problem}")
            try:
                advance(self.store, config)
                with self.store.transaction() as transaction:
                    job = transaction.job(self.job_id)
                    if job is None or job["state"] not in ("waiting", "granted"):
                        raise Cancelled
                    if not 0 <= now - seen_at < SEEN_EVERY_S:
                        transaction.update(self.job_id, seen_at=now)
                        seen_at = now
                    if job["state"] == "granted":
                        needs = needs_of(job, transaction, config)
                        transaction.update(
                            self.job_id, ("granted",), state="running", started_at=now, reason=""
                        )
                        return needs
                broken_since = None
            except sqlite3.Error as error:
                broken_since = broken_since or time.monotonic()
                if time.monotonic() - broken_since > STORE_PATIENCE_S:
                    raise
                self.say(f"cannot read the queue, trying again: {error}")
                self.signals.wait(RUNNING_CHECK_EVERY_S)
                continue
            if job["reason"] != told and time.monotonic() >= tell_at:
                told, tell_at = job["reason"], time.monotonic() + TELL_EVERY_S
                self.say(f"waits: {told}")
            if config.warn_wait_s and not warned and now - queued_at >= config.warn_wait_s:
                warned = True
                self.say(f"WARNING: has waited {(now - queued_at) / 60:.0f} min: {job['reason']}")
            self.signals.wait(CHECK_EVERY_S)

    def _withdraw(self) -> None:
        with self.store.transaction() as transaction:
            transaction.update(
                self.job_id, state="cancelled", ended_at=time.time(), reason="stopped by a signal"
            )
            transaction.forget_lock(self.job_id)
            ask_for_plan(transaction)


class _Supervisor:
    def __init__(self, waiter: _Waiter, order: Order, needs: Needs) -> None:
        self.waiter = waiter
        self.store = waiter.store
        self.job_id = waiter.job_id
        self.command = order.command
        self.memory_limit_mb = order.memory_limit_mb
        self.rechecks = order.recheck
        self.needs = needs
        self.memory_mb = 0.0
        self.interrupted = False
        self.samples: list[Sample] = []
        self.counters = read_counters(time.time())
        self.started = time.monotonic()
        self.leader = 0
        self.guard = 0
        self.reaped_cpu_s = 0.0
        self.known: set[str] = set()
        self.cpu_by_process: dict[str, float] = {}
        self.peak_mb = 0.0
        self.sampled_at = self.started
        self.exit_status: int | None = None
        self.state = "done"

    def run(self) -> Outcome:
        guard_pipe = self._launch()
        while self.exit_status is None:
            self._reap()
            if self.exit_status is not None:
                break
            for number in self.waiter.signals.take():
                self.interrupted = True
                self._pass_on(number)
            elapsed = time.monotonic() - self.started
            limit = self.needs.time_limit_s
            if limit and elapsed >= limit:
                self.waiter.say(f"ran past its {limit:g} s limit; ending it")
                self._stop("timed_out")
                break
            if ending := self._check_in():
                self.waiter.say(ENDINGS[ending])
                self._stop(ending)
                break
            if self.memory_limit_mb and self.memory_mb > self.memory_limit_mb:
                self.waiter.say(
                    f"holds {self.memory_mb:.0f} MB, over its {self.memory_limit_mb:.0f} MB limit; "
                    "ending it"
                )
                self._stop("over_memory")
                break
            pause = min(RUNNING_CHECK_EVERY_S, limit - elapsed if limit else RUNNING_CHECK_EVERY_S)
            self.waiter.signals.wait(pause)
        end_family(self.leader, self.known, signal.SIGTERM, self._config().kill_grace_s)
        outcome = self._finish()
        self._dismiss_guard(guard_pipe)
        return outcome

    def _dismiss_guard(self, guard_pipe: int) -> None:
        try:
            os.write(guard_pipe, GO)
        except BrokenPipeError:
            self.waiter.say("its guard process had already died")
        os.close(guard_pipe)
        os.waitpid(self.guard, 0)

    def _config(self) -> Config:
        return self.waiter.config_file.current

    def _launch(self) -> int:
        go_reader, go_writer = os.pipe()
        self.leader = os.fork()
        if self.leader == 0:
            os.close(go_writer)
            _command_process(self.command, self.job_id, go_reader)
        os.close(go_reader)
        guard_reader, guard_writer = os.pipe()
        self.guard = os.fork()
        if self.guard == 0:
            os.close(go_writer)
            os.close(guard_writer)
            _guard_process(self.store.folder, self.job_id, guard_reader, self._config())
        os.close(guard_reader)
        leader = snapshot().get(self.leader)
        if leader is not None:
            self.known.add(leader.identity)
        self._save(leader=self.leader, members=json.dumps(sorted(self.known)))
        os.write(go_writer, GO)
        os.close(go_writer)
        return guard_writer

    def _save(self, **values: object) -> None:
        with self.store.transaction() as transaction:
            transaction.update(self.job_id, ("running",), **values)

    def _reap(self) -> None:
        pid, status, usage = os.wait4(self.leader, os.WNOHANG)
        if pid == 0:
            return
        self.exit_status = os.waitstatus_to_exitcode(status)
        peak = usage.ru_maxrss / 1024 / (1024 if sys.platform == "darwin" else 1)
        self.peak_mb = max(self.peak_mb, peak)
        self.reaped_cpu_s = usage.ru_utime + usage.ru_stime

    def _pass_on(self, number: int) -> None:
        for pid in family(snapshot(), self.leader, self.known):
            send_signal(pid, number)

    def _stop(self, state: str) -> None:
        self.state = state
        end_family(self.leader, self.known, signal.SIGTERM, self._config().kill_grace_s)
        while self.exit_status is None:
            self._reap()
            self.waiter.signals.wait(0.05)

    def _check_in(self) -> str | None:
        sample_s = min(self._config().sample_s, (time.monotonic() - self.started) / 2 + 0.2)
        if self.memory_limit_mb:
            sample_s = min(sample_s, RUNNING_CHECK_EVERY_S)
        changes = {}
        if time.monotonic() - self.sampled_at >= sample_s:
            changes = self._sample()
        try:
            with self.store.transaction() as transaction:
                if changes:
                    transaction.update(self.job_id, ("running",), **changes)
                now = time.time()
                reading = observe(transaction, self._config(), now)
                job = transaction.job(self.job_id)
                if job and job["cancel_asked"]:
                    return "cancelled"
                if must_give_way(transaction, self._config(), reading, self.job_id, now):
                    return "displaced"
                return None
        except sqlite3.Error:
            return None

    def _sample(self) -> dict[str, object]:
        now = time.monotonic()
        members = family(snapshot(), self.leader, self.known)
        self.known = {process.identity for process in members.values()}
        memory_mb = sum(process.memory_mb for process in members.values())
        self.memory_mb = memory_mb
        self.peak_mb = max(self.peak_mb, memory_mb)
        used_before = sum(self.cpu_by_process.values())
        for process in members.values():
            self.cpu_by_process[process.identity] = process.cpu_s
        used_s = sum(self.cpu_by_process.values()) - used_before
        cores = used_s / max(0.1, now - self.sampled_at)
        self.sampled_at = now
        self._watch_the_machine(cores)
        return {
            "used_mb": memory_mb,
            "used_cpu": cores,
            "members": json.dumps(sorted(self.known)),
        }

    def _watch_the_machine(self, own_cpu: float) -> None:
        before, self.counters = self.counters, read_counters(time.time())
        reading = reading_between(before, self.counters, self._config().sample_s)
        if reading is None:
            return
        self.samples.append(
            Sample(
                seconds=self.counters.at - before.at,
                cores=reading.cores,
                cpu_idle_pct=reading.cpu_idle_pct,
                own_cpu=own_cpu,
                swapping=reading.swap_out_mb_per_s > self._config().policy.max_swap_out_mb_per_s,
            )
        )

    def _verdict(self, code: int, crowding: Crowding | None) -> str:
        if crowding is None:
            return ""
        if not crowding.crowded:
            return f"failed with {code}; {crowding.describe()}, so look at the code first"
        advice = "" if self.rechecks else "; run it again with --recheck before changing the code"
        return f"failed with {code} while {crowding.describe()}{advice}"

    def _finish(self) -> Outcome:
        status = self.exit_status or 0
        duration_s = max(0.01, time.monotonic() - self.started)
        cpu_s = max(sum(self.cpu_by_process.values()), self.reaped_cpu_s)
        own_code = 128 - status if status < 0 else status
        code = {
            "timed_out": TIMED_OUT_CODE,
            "over_memory": OVER_MEMORY_CODE,
            "cancelled": QUEUE_ERROR_CODE,
        }.get(self.state, own_code)
        failed_by_itself = (
            code != 0 and self.state in ("done", "timed_out") and not self.interrupted
        )
        unseen_cpu_s = max(0.0, self.reaped_cpu_s - sum(self.cpu_by_process.values()))
        crowding = judge(self.samples, unseen_cpu_s / duration_s) if failed_by_itself else None
        verdict = self._verdict(code, crowding)
        try:
            with self.store.transaction() as transaction:
                transaction.update(
                    self.job_id,
                    ("running",),
                    state=self.state,
                    ended_at=time.time(),
                    exit_code=own_code,
                    peak_mb=self.peak_mb,
                    average_cpu=cpu_s / duration_s,
                    duration_s=duration_s,
                    reason=verdict,
                )
                transaction.forget_lock(self.job_id)
                transaction.keep_newest(self._config().history_kept)
                ask_for_plan(transaction)
        except sqlite3.Error as error:
            self.waiter.say(f"could not save its result: {error}")
        if verdict:
            self.waiter.say(verdict)
        displaced = self.state == "displaced" and not self.interrupted
        return Outcome(code, failed_by_itself, crowding, displaced)


def _command_process(command: list[str], job_id: int, go_reader: int) -> NoReturn:
    try:
        signal.set_wakeup_fd(-1)
        os.setpgid(0, 0)
        for number in (*PASSED_SIGNALS, signal.SIGCHLD):
            if signal.getsignal(number) != signal.SIG_IGN:
                signal.signal(number, signal.SIG_DFL)
        if os.read(go_reader, 1) != GO:
            os._exit(QUEUE_ERROR_CODE)
        os.environ[INSIDE_JOB] = str(job_id)
        if os.isatty(0):
            os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
        _become(command)
    finally:
        os._exit(QUEUE_ERROR_CODE)


def _become(command: list[str]) -> NoReturn:
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
    try:
        os.execvp(command[0], command)
    except FileNotFoundError:
        code = NOT_FOUND_CODE
    except OSError:
        code = CANNOT_RUN_CODE
    os.write(2, f"cpuplumber: cannot run {command[0]}\n".encode("utf-8", "replace"))
    os._exit(code)


def _guard_process(folder: Path, job_id: int, reader: int, config: Config) -> NoReturn:
    try:
        signal.set_wakeup_fd(-1)
        os.setsid()
        for number in PASSED_SIGNALS:
            signal.signal(number, signal.SIG_IGN)
        nowhere = os.open(os.devnull, os.O_RDWR)
        for stream in (0, 1, 2):
            os.dup2(nowhere, stream)
        if os.read(reader, 1) != GO:
            _clean_up_after_runner(Store(folder), job_id, config)
    finally:
        os._exit(0)


def _clean_up_after_runner(store: Store, job_id: int, config: Config) -> None:
    with store.transaction() as transaction:
        job = transaction.job(job_id)
    if job is None or job["state"] != "running":
        return
    end_leftovers(job, config.kill_grace_s)
    with store.transaction() as transaction:
        transaction.update(
            job_id,
            ("running",),
            state="lost",
            ended_at=time.time(),
            reason="its cpuplumber process died",
        )
        transaction.forget_lock(job_id)
        ask_for_plan(transaction)
