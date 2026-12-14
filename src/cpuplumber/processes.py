from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

POLL_S = 0.05
KILL_ROUNDS_S = 5.0


@dataclass(frozen=True)
class Process:
    pid: int
    parent: int
    group: int
    born: str
    memory_mb: float
    cpu_s: float

    @property
    def identity(self) -> str:
        return f"{self.pid}@{self.born}"


def snapshot() -> dict[int, Process]:
    found = _from_proc(Path("/proc")) if sys.platform.startswith("linux") else _from_ps()
    return {process.pid: process for process in found}


def family(
    processes: dict[int, Process], leader: int | None, known: set[str]
) -> dict[int, Process]:
    members = {
        pid: process
        for pid, process in processes.items()
        if process.identity in known or (leader is not None and process.group == leader)
    }
    grew = True
    while grew:
        grew = False
        for pid, process in processes.items():
            if pid not in members and process.parent in members:
                members[pid] = process
                grew = True
    return members


def end_family(leader: int | None, known: set[str], first_signal: int, grace_s: float) -> None:
    known = set(known)
    signalled: set[str] = set()
    started = time.monotonic()
    while time.monotonic() - started < grace_s + KILL_ROUNDS_S:
        members = family(snapshot(), leader, known)
        members.pop(os.getpid(), None)
        if not members:
            return
        out_of_time = time.monotonic() - started >= grace_s
        for process in members.values():
            known.add(process.identity)
            if out_of_time:
                send_signal(process.pid, signal.SIGKILL)
            elif process.identity not in signalled:
                signalled.add(process.identity)
                send_signal(process.pid, first_signal)
                send_signal(process.pid, signal.SIGCONT)
        time.sleep(POLL_S)


def send_signal(pid: int, number: int) -> None:
    try:
        os.kill(pid, number)
    except (ProcessLookupError, PermissionError):
        pass


def _from_ps() -> list[Process]:
    output = subprocess.run(
        ["/bin/ps", "-A", "-o", "pid=,ppid=,pgid=,stat=,rss=,time=,lstart="],
        capture_output=True,
        text=True,
        errors="replace",
        env={"LC_ALL": "C"},
        check=False,
    ).stdout
    return [process for line in output.splitlines() if (process := _parse_ps(line))]


def _parse_ps(line: str) -> Process | None:
    parts = line.split()
    if len(parts) < 11 or parts[3].startswith("Z"):
        return None
    return Process(
        pid=int(parts[0]),
        parent=int(parts[1]),
        group=int(parts[2]),
        born=" ".join(parts[6:]),
        memory_mb=int(parts[4]) / 1024,
        cpu_s=_seconds(parts[5]),
    )


def _seconds(text: str) -> float:
    days, _, clock = text.rpartition("-")
    total = 0.0
    for part in clock.split(":"):
        total = total * 60 + float(part)
    return total + int(days or 0) * 86400


def _from_proc(proc: Path) -> list[Process]:
    boot = (proc / "sys/kernel/random/boot_id").read_text().strip()
    ticks = os.sysconf("SC_CLK_TCK")
    page_mb = os.sysconf("SC_PAGE_SIZE") / 1024 / 1024
    found = []
    for folder in proc.iterdir():
        if not folder.name.isdigit():
            continue
        try:
            fields = (folder / "stat").read_text(errors="replace").rpartition(")")[2].split()
        except OSError:
            continue
        if fields[0] in "ZX":
            continue
        found.append(
            Process(
                pid=int(folder.name),
                parent=int(fields[1]),
                group=int(fields[2]),
                born=f"{fields[19]}/{boot}",
                memory_mb=int(fields[21]) * page_mb,
                cpu_s=(int(fields[11]) + int(fields[12])) / ticks,
            )
        )
    return found
