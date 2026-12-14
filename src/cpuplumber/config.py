from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from cpuplumber.planner import Policy


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Rule:
    match: str
    priority: int | None = None
    memory_mb: float | None = None
    cpu: float | None = None
    time_limit_s: float | None = None
    alone: bool | None = None
    uses: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Config:
    policy: Policy = field(default_factory=Policy)
    sample_s: float = 5.0
    kill_grace_s: float = 5.0
    waiter_silent_s: float = 30.0
    warn_wait_s: float = 1200.0
    history_kept: int = 5000
    priority: int = 5
    memory_mb: float = 2048.0
    label_memory_floor_mb: float = 1024.0
    cpu: float = 1.0
    duration_s: float = 3600.0
    time_limit_s: float = 0.0
    rules: tuple[Rule, ...] = ()

    def rule_for(self, label: str) -> Rule:
        return next((r for r in self.rules if fnmatchcase(label, r.match)), Rule(match="*"))


NUMBERS: dict[str, dict[str, tuple[float, float]]] = {
    "machine": {
        "cpu_idle_floor_pct": (0, 99),
        "memory_free_floor_pct": (0, 99),
        "max_swap_out_mb_per_s": (0, 1e6),
        "max_jobs": (0, 1e6),
        "sample_s": (0.2, 600),
    },
    "queue": {
        "aging_s": (1, 1e9),
        "warn_wait_s": (0, 1e9),
        "waiter_silent_s": (5, 1e9),
        "kill_grace_s": (0, 600),
        "history_kept": (0, 1e7),
    },
    "defaults": {
        "priority": (0, 9),
        "memory_mb": (0, 1e9),
        "label_memory_floor_mb": (0, 1e9),
        "cpu": (0, 4096),
        "duration_s": (1, 1e9),
        "time_limit_s": (0, 1e9),
    },
}
RULE_NUMBERS = {
    name: NUMBERS["defaults"][name] for name in ("priority", "memory_mb", "cpu", "time_limit_s")
}
WHOLE_NUMBERS = {"max_jobs", "history_kept", "priority"}
POLICY_NAMES = {
    "cpu_idle_floor_pct",
    "memory_free_floor_pct",
    "max_swap_out_mb_per_s",
    "max_jobs",
    "aging_s",
}
READINGS_STAY_FRESH_FOR = 4


def config_path() -> Path:
    if named := os.environ.get("CPUPLUMBER_CONFIG"):
        return Path(named)
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "cpuplumber" / "config.toml"


def state_dir() -> Path:
    if named := os.environ.get("CPUPLUMBER_STATE_DIR"):
        return Path(named)
    base = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(base) / "cpuplumber"


def load(path: Path) -> Config:
    try:
        with path.open("rb") as file:
            return parse(tomllib.load(file))
    except FileNotFoundError:
        return Config()
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"cannot read {path}: {error}") from error
    except ConfigError as error:
        raise ConfigError(f"{path}: {error}") from error


def parse(document: dict[str, Any]) -> Config:
    _only_known(document, {*NUMBERS, "resources", "rule"}, "the file")
    values: dict[str, Any] = {}
    for section, allowed in NUMBERS.items():
        table = _table(document.get(section, {}), section)
        values |= _numbers(table, allowed, section)
    resources = _counts(document.get("resources", {}), "resources")
    rules = document.get("rule", [])
    if not isinstance(rules, list):
        raise ConfigError("write rules as [[rule]]")
    policy_values = {name: values.pop(name) for name in POLICY_NAMES & values.keys()}
    sample_s = values.get("sample_s", Config.sample_s)
    policy = Policy(
        **policy_values,
        resources=resources,
        reading_fresh_s=sample_s * READINGS_STAY_FRESH_FOR,
    )
    return Config(
        policy=policy, rules=tuple(_rule(rule, resources) for rule in rules), **values
    )


def _rule(table: Any, resources: dict[str, int]) -> Rule:
    table = _table(table, "rule")
    _only_known(table, {*RULE_NUMBERS, "match", "alone", "uses"}, "rule")
    match = table.get("match")
    if not isinstance(match, str) or not match:
        raise ConfigError('each rule needs match = "a label or pattern"')
    alone = table.get("alone")
    if alone is not None and not isinstance(alone, bool):
        raise ConfigError("rule.alone must be true or false")
    uses = _counts(table.get("uses", {}), "rule.uses")
    check_uses(uses, resources)
    numbers = {name: table[name] for name in RULE_NUMBERS if name in table}
    return Rule(match=match, alone=alone, uses=uses, **_numbers(numbers, RULE_NUMBERS, "rule"))


def check_uses(uses: dict[str, int], resources: dict[str, int]) -> None:
    for name, count in uses.items():
        if name not in resources:
            raise ConfigError(f"resource {name!r} is not listed under [resources]")
        if count > resources[name]:
            raise ConfigError(f"resource {name!r} has {resources[name]} units, {count} asked for")


def _table(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{name} must be a table")
    return value


def _only_known(table: dict[str, Any], known: set[str], where: str) -> None:
    if unknown := sorted(table.keys() - known):
        raise ConfigError(f"unknown name in {where}: {', '.join(unknown)}")


def _numbers(
    table: dict[str, Any], allowed: dict[str, tuple[float, float]], where: str
) -> dict[str, float]:
    _only_known(table, set(allowed), where)
    for name, value in table.items():
        low, high = allowed[name]
        kinds = int if name in WHOLE_NUMBERS else (int, float)
        if isinstance(value, bool) or not isinstance(value, kinds) or not low <= value <= high:
            kind = "a whole number" if name in WHOLE_NUMBERS else "a number"
            raise ConfigError(f"{where}.{name} must be {kind} from {low:g} to {high:g}")
    return dict(table)


def _counts(value: Any, where: str) -> dict[str, int]:
    for name, count in _table(value, where).items():
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ConfigError(f"{where}.{name} must be a whole number of 1 or more")
    return dict(value)
