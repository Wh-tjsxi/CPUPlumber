from __future__ import annotations

from dataclasses import dataclass

SUCCESSES_TO_LOOK_BACK = 3
MARGIN_START_PCT = 120
MARGIN_STEP_UP_PCT = 20
MARGIN_STEP_DOWN_PCT = 10
MARGIN_MAX_PCT = 160
MARGIN_MIN_PCT = 110
CLEAN_RUNS_TO_STEP_DOWN = 5
CLEAN_RUN_MAX_USE = 0.9
KILLED_EXIT_CODE = 137
SMALLEST_MEMORY_MB = 64.0
SMALLEST_CPU = 0.1
SHORTEST_DURATION_S = 1.0


@dataclass(frozen=True)
class PastRun:
    state: str
    exit_code: int | None
    reserved_mb: float
    peak_mb: float
    average_cpu: float
    duration_s: float
    under_pressure: bool


@dataclass(frozen=True)
class Estimate:
    memory_mb: float
    cpu: float
    duration_s: float


def margin_pct(oldest_first: list[PastRun]) -> int:
    margin = MARGIN_START_PCT
    clean_runs = 0
    for run in oldest_first:
        if run.exit_code == KILLED_EXIT_CODE and run.state == "done" or run.under_pressure:
            margin = min(MARGIN_MAX_PCT, margin + MARGIN_STEP_UP_PCT)
            clean_runs = 0
        elif _succeeded(run) and run.peak_mb <= CLEAN_RUN_MAX_USE * run.reserved_mb:
            clean_runs += 1
            if clean_runs == CLEAN_RUNS_TO_STEP_DOWN:
                margin = max(MARGIN_MIN_PCT, margin - MARGIN_STEP_DOWN_PCT)
                clean_runs = 0
        else:
            clean_runs = 0
    return margin


def estimate(oldest_first: list[PastRun]) -> Estimate | None:
    recent = _recent(oldest_first)
    if not recent:
        return None
    peak = max(run.peak_mb for run in recent)
    return Estimate(
        memory_mb=max(SMALLEST_MEMORY_MB, peak * margin_pct(oldest_first) / 100),
        cpu=max(SMALLEST_CPU, max(run.average_cpu for run in recent)),
        duration_s=max(SHORTEST_DURATION_S, max(run.duration_s for run in recent)),
    )


def _recent(oldest_first: list[PastRun]) -> list[PastRun]:
    recent: list[PastRun] = []
    successes = 0
    for run in reversed(oldest_first):
        recent.append(run)
        successes += _succeeded(run)
        if successes == SUCCESSES_TO_LOOK_BACK:
            break
    return recent if successes else []


def _succeeded(run: PastRun) -> bool:
    return run.state == "done" and run.exit_code == 0
