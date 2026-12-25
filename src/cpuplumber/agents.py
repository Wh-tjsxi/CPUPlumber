from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

HOOK_COMMAND = "cpuplumber hook claude-code"
LONGEST_TOOL_WAIT_MS = 600_000
TICKET = "--ticket --wait-for 9m "
MORE_FOLLOWS = re.compile(r"&&|\|\||;|\n|(?<![<>&])&(?![>&\d])")
MAY_HIDE_UNFINISHED = re.compile(r">(?!&1)[^|]*\||\|(?!\s*(?:tail|head|tee|cat)\b)")
TEXT_BLOCK = (
    r"<<-?[ \t]*(?P<quote>['\"]?)(?P<tag>\w+)(?P=quote)[ \t]*(?:>>?[ \t]*[\w./~-]+[ \t]*)?\n"
    r"(?:[^\n]*\n)*?\t*(?P=tag)(?=\n)"
)
PIECE = (
    r"(?:[^;&|<>()`'\"\\#$\n]|\\[^\n]|\$\w|'[^']*'|\"(?:[^\"$`\\]|\\.|\$\w)*\"|\|(?![|&])"
    rf"|>&\d|>>?[ \t]*(?=[\w./~-])|{TEXT_BLOCK})"
)
EARLIER = rf"(?:{PIECE}*+(?:&&|\|\||;|\n))"
VARIABLES = r"""(?:[A-Za-z_]\w*=[^\s;&|<>$`"']*\s+)*"""
BEFORE = rf"(?P<before>{EARLIER}*?\s*{VARIABLES})"
LAUNCHER = r"(?:(?:npx|bunx|pnpm\s+exec|yarn\s+exec|uv\s+run|poetry\s+run)\s+)?"
TESTS = (
    r"(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?test",
    LAUNCHER + r"(?:vitest|jest|pytest|tox|playwright\s+test)",
    r"python3?\s+-m\s+(?:pytest|unittest)",
    r"cargo\s+(?:test|nextest\s+run)",
    r"(?:go|swift|dotnet|bazel|mvn|make)\s+test",
    r"(?:\./gradlew|gradle)\s+(?:test|check)",
)
BUILDS = (
    r"(?:npm|pnpm|yarn|bun)\s+run\s+(?:build|typecheck|type-check)",
    r"(?:pnpm|yarn)\s+build",
    LAUNCHER + r"(?:tsc|webpack|(?:next|vite)\s+build)",
    r"cargo\s+(?:build|check|clippy)",
    r"(?:go|swift|dotnet|bazel)\s+build",
    r"mvn\s+(?:package|verify)",
    r"make(?:\s+-j\s*\d*)?(?:\s+(?:build|all)|(?=\s*(?:$|[;&|]|\d?>)))",
    r"(?:\./gradlew|gradle)\s+(?:build|assemble)",
)
NEVER_ENDS = re.compile(r"--watch(?!=false)|--ui\b")


def _heavy(patterns: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(rf"{BEFORE}(?P<heavy>(?:{'|'.join(patterns)})(?=[\s;&|<>]|$).*)", re.DOTALL)


HEAVY_TEST = _heavy(TESTS)
HEAVY_BUILD = _heavy(BUILDS)


def queued(command: str, may_use_ticket: bool = False) -> str | None:
    if "cpuplumber" in command or NEVER_ENDS.search(command):
        return None
    found = [
        (match, options)
        for pattern, options in ((HEAVY_TEST, "--recheck "), (HEAVY_BUILD, ""))
        if (match := pattern.match(command))
    ]
    if not found:
        return None
    match, options = min(found, key=lambda one: one[0].start("heavy"))
    heavy = match["heavy"].strip()
    hidden = MORE_FOLLOWS.search(heavy) or MAY_HIDE_UNFINISHED.search(heavy)
    ticket = TICKET if may_use_ticket and not hidden else ""
    return f"{match['before']}cpuplumber run {ticket}{options}-- {match['heavy']}"


def answer(call: dict[str, Any]) -> dict[str, Any] | None:
    if call.get("tool_name") != "Bash":
        return None
    tool_input = call.get("tool_input") or {}
    in_background = bool(tool_input.get("run_in_background"))
    command = queued(str(tool_input.get("command", "")), may_use_ticket=not in_background)
    if command is None:
        return None
    changed = {**tool_input, "command": command}
    if not in_background:
        changed["timeout"] = LONGEST_TOOL_WAIT_MS
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "updatedInput": changed,
            "additionalContext": (
                "This heavy command goes through the cpuplumber queue. It may wait before it "
                "starts. If it fails, read cpuplumber's last line: it says whether the machine "
                "was too busy for the result to be trusted. If it says the job is not finished, "
                "do not run it again: use the cpuplumber wait command it shows."
            ),
        }
    }


def settings_path() -> Path:
    folder = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(folder) if folder else Path.home() / ".claude") / "settings.json"


def read_settings(path: Path) -> dict[str, Any]:
    try:
        settings = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(settings, dict):
        raise ValueError(f"{path} does not hold a JSON object")
    return settings


def with_hook(settings: dict[str, Any]) -> dict[str, Any]:
    clean = without_hook(settings)
    hooks = clean.get("hooks", {})
    ours = {"matcher": "Bash", "hooks": [{"type": "command", "command": HOOK_COMMAND}]}
    return {**clean, "hooks": {**hooks, "PreToolUse": [*hooks.get("PreToolUse", []), ours]}}


def without_hook(settings: dict[str, Any]) -> dict[str, Any]:
    if not has_hook(settings):
        return settings
    hooks = dict(settings["hooks"])
    groups = []
    for group in hooks.pop("PreToolUse"):
        kept = [hook for hook in group.get("hooks", []) if hook.get("command") != HOOK_COMMAND]
        if kept:
            groups.append({**group, "hooks": kept})
    if groups:
        hooks["PreToolUse"] = groups
    rest = {name: value for name, value in settings.items() if name != "hooks"}
    return {**rest, "hooks": hooks} if hooks else rest


def has_hook(settings: dict[str, Any]) -> bool:
    return any(
        hook.get("command") == HOOK_COMMAND
        for group in settings.get("hooks", {}).get("PreToolUse", [])
        for hook in group.get("hooks", [])
    )


def save_settings(path: Path, settings: dict[str, Any]) -> Path | None:
    target = path.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if target.exists():
        backup = target.with_name(target.name + ".before-cpuplumber")
        shutil.copy2(target, backup)
    fresh = target.with_name(target.name + ".new-cpuplumber")
    fresh.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n")
    if backup:
        shutil.copymode(target, fresh)
    os.replace(fresh, target)
    return backup
