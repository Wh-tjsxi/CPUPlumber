from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from cpuplumber.planner import Reading

MB = 1024 * 1024
LONGEST_GAP_IN_SAMPLES = 3


@dataclass(frozen=True)
class Counters:
    at: float
    cpu_total: float
    cpu_idle: float
    swapped_out_bytes: float
    memory_free_pct: float
    memory_total_mb: float
    cores: int


class UnsupportedSystem(Exception):
    pass


def read_counters(now: float) -> Counters:
    if sys.platform == "darwin":
        return _mac_counters(now)
    if sys.platform.startswith("linux"):
        return _linux_counters(now, Path("/proc"))
    raise UnsupportedSystem(f"no support for {sys.platform}; macOS and Linux only")


def reading_between(before: Counters, after: Counters, sample_s: float) -> Reading | None:
    seconds = after.at - before.at
    ticks = after.cpu_total - before.cpu_total
    if not 0 < seconds <= sample_s * LONGEST_GAP_IN_SAMPLES or ticks <= 0:
        return None
    idle = (after.cpu_idle - before.cpu_idle) * 100 / ticks
    swapped = max(0.0, after.swapped_out_bytes - before.swapped_out_bytes)
    return Reading(
        at=after.at,
        cpu_idle_pct=min(100.0, max(0.0, idle)),
        memory_free_pct=after.memory_free_pct,
        swap_out_mb_per_s=swapped / MB / seconds,
        memory_total_mb=after.memory_total_mb,
        cores=after.cores,
        since=before.at,
    )


def _linux_counters(now: float, proc: Path) -> Counters:
    cpu_line = (proc / "stat").read_text().splitlines()[0]
    ticks = [int(value) for value in cpu_line.split()[1:9]]
    memory = dict(
        line.split(":", 1) for line in (proc / "meminfo").read_text().splitlines() if ":" in line
    )
    total_kb = int(memory["MemTotal"].split()[0])
    available_kb = int(memory["MemAvailable"].split()[0])
    paging = dict(line.split() for line in (proc / "vmstat").read_text().splitlines())
    return Counters(
        at=now,
        cpu_total=sum(ticks),
        cpu_idle=ticks[3] + ticks[4],
        swapped_out_bytes=int(paging.get("pswpout", 0)) * os.sysconf("SC_PAGE_SIZE"),
        memory_free_pct=available_kb * 100 / total_kb,
        memory_total_mb=total_kb / 1024,
        cores=os.cpu_count() or 1,
    )


HOST_CPU_LOAD = 3
CPU_LOAD_WORDS = 4
CPU_IDLE_WORD = 2
HOST_MEMORY = 4
MEMORY_WORDS = 38
SWAPOUTS_WORD = 30


def _mac_counters(now: float) -> Counters:
    system = ctypes.CDLL(None, use_errno=True)
    system.mach_host_self.restype = ctypes.c_uint
    host = system.mach_host_self()
    try:
        load = _host_words(system.host_statistics, host, HOST_CPU_LOAD, CPU_LOAD_WORDS)
        memory = _host_words(system.host_statistics64, host, HOST_MEMORY, MEMORY_WORDS)
    finally:
        task = ctypes.c_uint.in_dll(system, "mach_task_self_")
        system.mach_port_deallocate(task, host)
    swapouts = memory[SWAPOUTS_WORD] + (memory[SWAPOUTS_WORD + 1] << 32)
    return Counters(
        at=now,
        cpu_total=sum(load),
        cpu_idle=load[CPU_IDLE_WORD],
        swapped_out_bytes=swapouts * os.sysconf("SC_PAGE_SIZE"),
        memory_free_pct=_sysctl_number(system, b"kern.memorystatus_level"),
        memory_total_mb=_sysctl_number(system, b"hw.memsize") / MB,
        cores=os.cpu_count() or 1,
    )


def _host_words(call, host: int, kind: int, words: int) -> list[int]:
    values = (ctypes.c_uint * words)()
    count = ctypes.c_uint(words)
    if call(host, kind, values, ctypes.byref(count)) != 0:
        raise OSError(f"host statistics {kind} are not available")
    return list(values)


def _sysctl_number(system, name: bytes) -> int:
    value = ctypes.c_uint64(0)
    size = ctypes.c_size_t(ctypes.sizeof(value))
    if system.sysctlbyname(name, ctypes.byref(value), ctypes.byref(size), None, 0) != 0:
        raise OSError(ctypes.get_errno(), f"sysctl {name.decode()} is not available")
    return value.value
