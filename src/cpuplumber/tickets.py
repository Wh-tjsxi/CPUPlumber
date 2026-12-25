from __future__ import annotations

import fcntl
import os
import shutil
import stat
import sys
import tempfile
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn

FINISHED_KEPT = 100
LOOK_EVERY_S = 0.2
LOST_CODE = 125
NEW = "new-"

Work = Callable[[Callable[[int], None]], int]


class Ticket:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.output = folder / "output"

    @property
    def number(self) -> int | None:
        return int(self.folder.name) if self.folder.name.isdigit() else None

    def code(self) -> int | None:
        if (code := self._saved_code()) is not None:
            return code
        if not self._keeper_is_gone():
            return None
        code = self._saved_code()
        return LOST_CODE if code is None else code

    @property
    def lost(self) -> bool:
        return self._saved_code() is None and self._keeper_is_gone()

    def wait(self, seconds: float) -> int | None:
        deadline = time.monotonic() + seconds
        while (code := self.code()) is None and time.monotonic() < deadline:
            time.sleep(min(LOOK_EVERY_S, max(0.0, deadline - time.monotonic())))
        return code

    def current_job(self) -> int | None:
        try:
            return int((self.folder / "job").read_text())
        except (FileNotFoundError, ValueError):
            return self.number

    def _saved_code(self) -> int | None:
        try:
            return int((self.folder / "exit").read_text())
        except FileNotFoundError:
            return None

    def _keeper_is_gone(self) -> bool:
        try:
            lock = os.open(self.folder / "lock", os.O_RDWR)
        except FileNotFoundError:
            return False
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False
        finally:
            os.close(lock)


def find(state: Path, number: int) -> Ticket | None:
    folder = state / "tickets" / str(number)
    return Ticket(folder) if folder.is_dir() else None


def start(state: Path, work: Work) -> Ticket:
    root = state / "tickets"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    _forget_old(root)
    folder = Path(tempfile.mkdtemp(prefix=NEW, dir=root))
    reader, writer = os.pipe()
    sys.stdout.flush()
    sys.stderr.flush()
    child = os.fork()
    if child == 0:
        os.close(reader)
        _keep(folder, writer, work)
    os.close(writer)
    os.waitpid(child, 0)
    number = os.read(reader, 32).decode()
    os.close(reader)
    return Ticket(root / number if number else folder)


def _keep(folder: Path, writer: int, work: Work) -> NoReturn:
    code = LOST_CODE
    try:
        os.setsid()
        if os.fork():
            os._exit(0)
        lock = os.open(folder / "lock", os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        _redirect(folder / "output")
        keeper = _Keeper(folder, writer)
        try:
            code = work(keeper.queued)
        except Exception:
            traceback.print_exc()
        sys.stdout.flush()
        sys.stderr.flush()
        _write(keeper.folder / "exit", str(code))
    finally:
        os._exit(code)


class _Keeper:
    def __init__(self, folder: Path, writer: int) -> None:
        self.folder = folder
        self.writer = writer

    def queued(self, job_id: int) -> None:
        _write(self.folder / "job", str(job_id))
        if not self.folder.name.startswith(NEW):
            return
        numbered = self.folder.with_name(str(job_id))
        shutil.rmtree(numbered, ignore_errors=True)
        self.folder = self.folder.rename(numbered)
        try:
            os.write(self.writer, str(job_id).encode())
        except BrokenPipeError:
            pass
        os.close(self.writer)


def _redirect(output: Path) -> None:
    if not stat.S_ISREG(os.fstat(0).st_mode):
        os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
    saved = os.open(output, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
    os.dup2(saved, 1)
    os.dup2(saved, 2)
    os.close(saved)


def _write(path: Path, text: str) -> None:
    fresh = path.with_name(path.name + ".new")
    fresh.write_text(text)
    os.replace(fresh, path)


def _forget_old(root: Path) -> None:
    ended = []
    for folder in root.iterdir():
        try:
            if Ticket(folder).code() is not None:
                ended.append((folder.stat().st_mtime, folder))
        except (FileNotFoundError, NotADirectoryError):
            continue
    ended.sort(reverse=True)
    for _, folder in ended[FINISHED_KEPT:]:
        shutil.rmtree(folder, ignore_errors=True)
