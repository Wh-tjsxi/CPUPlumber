from __future__ import annotations

import fcntl
import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any

from cpuplumber.learning import PastRun
from cpuplumber.machine import Counters
from cpuplumber.planner import READINGS_IN_MEDIAN, Decision, Ended, Reading

SCHEMA_VERSION = 1
LOCK_WAIT_S = 30
RUNS_LEARNED_FROM = 20
LIVE_STATES = ("waiting", "granted", "running")
ENDED_STATES = ("done", "timed_out", "over_memory", "displaced", "cancelled", "lost")
SCHEMA = (
    """CREATE TABLE jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        label TEXT NOT NULL, label_given INTEGER NOT NULL, command_key TEXT NOT NULL,
        asked_priority INTEGER, asked_memory_mb REAL, asked_cpu REAL,
        asked_time_limit_s REAL, asked_uses TEXT NOT NULL, asked_alone INTEGER NOT NULL,
        state TEXT NOT NULL DEFAULT 'waiting', reason TEXT NOT NULL DEFAULT 'queued',
        expected_start_at REAL, queued_at REAL NOT NULL, seen_at REAL NOT NULL,
        granted_at REAL, started_at REAL, ended_at REAL,
        priority INTEGER, reserved_mb REAL, reserved_cpu REAL, expected_s REAL,
        uses TEXT NOT NULL DEFAULT '{}', alone INTEGER NOT NULL DEFAULT 0,
        used_mb REAL, used_cpu REAL, leader INTEGER, members TEXT NOT NULL DEFAULT '[]',
        cancel_asked INTEGER NOT NULL DEFAULT 0, under_pressure INTEGER NOT NULL DEFAULT 0,
        exit_code INTEGER, peak_mb REAL, average_cpu REAL, duration_s REAL)""",
    "CREATE INDEX jobs_by_state ON jobs (state)",
    "CREATE INDEX jobs_by_command ON jobs (command_key, id)",
    "CREATE INDEX jobs_by_label ON jobs (label, id)",
    "CREATE TABLE readings (at REAL PRIMARY KEY, reading TEXT NOT NULL)",
    "CREATE TABLE shared (name TEXT PRIMARY KEY, value TEXT NOT NULL)",
)

Row = sqlite3.Row


class StoreError(Exception):
    pass


class Store:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.locks = folder / "live"
        self.locks.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = folder / "queue.sqlite3"
        with self.transaction():
            pass

    @contextmanager
    def transaction(self) -> Iterator[Transaction]:
        connection = sqlite3.connect(self.path, timeout=LOCK_WAIT_S, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("BEGIN IMMEDIATE")
            self._prepare(connection)
            yield Transaction(connection, self.locks)
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()

    def _prepare(self, connection: sqlite3.Connection) -> None:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            for statement in SCHEMA:
                connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        elif version != SCHEMA_VERSION:
            raise StoreError(f"{self.path} was written by another version of cpuplumber")


class Transaction:
    def __init__(self, connection: sqlite3.Connection, locks: Path) -> None:
        self.connection = connection
        self.locks = locks

    def add(self, values: dict[str, Any]) -> tuple[int, int]:
        names = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        cursor = self.connection.execute(
            f"INSERT INTO jobs ({names}) VALUES ({marks})", tuple(values.values())
        )
        job_id = int(cursor.lastrowid or 0)
        lock = os.open(self._lock_path(job_id), os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return job_id, lock

    def job(self, job_id: int) -> Row | None:
        return self.connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()

    def jobs(self, *states: str) -> list[Row]:
        marks = ", ".join("?" for _ in states)
        return self.connection.execute(
            f"SELECT * FROM jobs WHERE state IN ({marks}) ORDER BY id", states
        ).fetchall()

    def update(self, job_id: int, only_if: tuple[str, ...] = LIVE_STATES, **values: Any) -> bool:
        changes = ", ".join(f"{name} = ?" for name in values)
        marks = ", ".join("?" for _ in only_if)
        cursor = self.connection.execute(
            f"UPDATE jobs SET {changes} WHERE id = ? AND state IN ({marks})",
            (*values.values(), job_id, *only_if),
        )
        return cursor.rowcount == 1

    def owner_is_gone(self, job_id: int) -> bool:
        try:
            lock = os.open(self._lock_path(job_id), os.O_RDWR)
        except FileNotFoundError:
            return True
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False
        finally:
            os.close(lock)

    def forget_lock(self, job_id: int) -> None:
        self._lock_path(job_id).unlink(missing_ok=True)

    def grant(self, decision: Decision, now: float) -> None:
        self.update(
            decision.id, ("waiting",), state="granted", granted_at=now, reason=decision.reason
        )

    def past_runs(self, command_key: str) -> list[PastRun]:
        return self._past("command_key = ?", command_key)

    def past_runs_of_label(self, label: str) -> list[PastRun]:
        return self._past("label_given = 1 AND label = ?", label)

    def _past(self, condition: str, value: str) -> list[PastRun]:
        rows = self.connection.execute(
            f"""SELECT state, exit_code, reserved_mb, peak_mb, average_cpu, duration_s,
                under_pressure FROM jobs WHERE {condition} AND peak_mb IS NOT NULL
                ORDER BY id DESC LIMIT ?""",
            (value, RUNS_LEARNED_FROM),
        ).fetchall()
        return [PastRun(**dict(row)) for row in reversed(rows)]

    def ended(self, limit: int, label: str | None = None) -> list[Row]:
        marks = ", ".join("?" for _ in ENDED_STATES)
        condition, values = ("AND label = ?", (label,)) if label else ("", ())
        return self.connection.execute(
            f"SELECT * FROM jobs WHERE state IN ({marks}) {condition} ORDER BY id DESC LIMIT ?",
            (*ENDED_STATES, *values, limit),
        ).fetchall()

    def ended_since(self, at: float) -> list[Ended]:
        rows = self.connection.execute(
            """SELECT started_at, ended_at, average_cpu FROM jobs
                WHERE ended_at > ? AND started_at IS NOT NULL AND average_cpu IS NOT NULL""",
            (at,),
        ).fetchall()
        return [Ended(*row) for row in rows]

    def keep_newest(self, count: int) -> None:
        marks = ", ".join("?" for _ in ENDED_STATES)
        self.connection.execute(
            f"""DELETE FROM jobs WHERE state IN ({marks}) AND id NOT IN (
                SELECT id FROM jobs WHERE state IN ({marks}) ORDER BY id DESC LIMIT ?)""",
            (*ENDED_STATES, *ENDED_STATES, count),
        )

    def shared(self, name: str) -> Any:
        row = self.connection.execute(
            "SELECT value FROM shared WHERE name = ?", (name,)
        ).fetchone()
        return json.loads(row["value"]) if row else None

    def share(self, name: str, value: Any) -> None:
        self.connection.execute(
            "INSERT OR REPLACE INTO shared (name, value) VALUES (?, ?)", (name, json.dumps(value))
        )

    def counters(self) -> Counters | None:
        value = self.shared("counters")
        return Counters(**value) if value else None

    def save_counters(self, counters: Counters) -> None:
        self.share("counters", asdict(counters))

    def readings(self) -> list[Reading]:
        rows = self.connection.execute("SELECT reading FROM readings ORDER BY at").fetchall()
        return [Reading(**json.loads(row["reading"])) for row in rows]

    def save_reading(self, reading: Reading) -> None:
        self.connection.execute(
            "INSERT OR REPLACE INTO readings (at, reading) VALUES (?, ?)",
            (reading.at, json.dumps(asdict(reading))),
        )
        self.connection.execute(
            """DELETE FROM readings WHERE at > ? OR at NOT IN (
                SELECT at FROM readings ORDER BY at DESC LIMIT ?)""",
            (reading.at, READINGS_IN_MEDIAN),
        )

    def mark_pressure(self, at: float) -> None:
        self.connection.execute(
            "UPDATE jobs SET under_pressure = 1 WHERE state = 'running' AND started_at < ?", (at,)
        )

    def _lock_path(self, job_id: int) -> Path:
        return self.locks / f"{job_id}.lock"
