from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, replace

from cpuplumber import __version__, agents, tickets
from cpuplumber.config import Config, ConfigError, config_path, load, state_dir
from cpuplumber.machine import UnsupportedSystem
from cpuplumber.planner import smoothed
from cpuplumber.runner import QUEUE_ERROR_CODE, Order, job_around_us, run
from cpuplumber.scheduler import FIRST_SAMPLE_S, ConfigFile, advance, ask_for_plan
from cpuplumber.store import LIVE_STATES, Row, Store, StoreError

UNFINISHED_CODE = 75
INTERRUPTED_CODE = 130
TICKET_WAIT_S = 90.0
MEMORY_UNITS = {"": 1, "M": 1, "MB": 1, "G": 1024, "GB": 1024}
TIME_UNITS = {"": 1, "S": 1, "M": 60, "H": 3600}
EXPECTED_ERRORS = (ConfigError, StoreError, UnsupportedSystem, OSError, sqlite3.Error)
SHOWN = (
    "id", "label", "state", "priority", "reason", "queued_at", "started_at", "ended_at",
    "expected_start_at", "reserved_mb", "reserved_cpu", "used_mb", "used_cpu", "peak_mb",
    "average_cpu", "duration_s", "exit_code",
)


def main(arguments: list[str] | None = None) -> int:
    options = _parser().parse_args(arguments)
    try:
        return options.action(options)
    except EXPECTED_ERRORS as error:
        print(f"cpuplumber: {error}", file=sys.stderr)
        return QUEUE_ERROR_CODE


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cpuplumber", description="Start each command when the machine has measured room for it."
    )
    parser.add_argument("--version", action="version", version=f"cpuplumber {__version__}")
    actions = parser.add_subparsers(required=True, metavar="action")

    running = actions.add_parser(
        "run",
        help="wait for room, run a command, return its exit code",
        usage="cpuplumber run [options] -- command [arguments]",
    )
    running.add_argument("--label", help="name shown in status and matched by config rules")
    running.add_argument("--priority", type=_priority, help="0 (first) to 9 (last)")
    running.add_argument("--memory", type=_memory_mb, metavar="SIZE", help="for example 500M or 4G")
    running.add_argument("--cpu", type=_amount, metavar="CORES", help="for example 2 or 0.5")
    running.add_argument("--time-limit", type=_seconds, metavar="TIME", help="for example 90s or 2h")
    running.add_argument(
        "--use", type=_use, action="append", default=[], metavar="NAME[=COUNT]",
        help="hold a resource listed in the config",
    )
    running.add_argument("--alone", action="store_true", help="run with no other cpuplumber job")
    running.add_argument(
        "--memory-limit", type=_memory_mb, metavar="SIZE", help="end the job when it holds more"
    )
    running.add_argument(
        "--restartable", action="store_true",
        help="safe to stop and run again when memory runs out",
    )
    running.add_argument(
        "--recheck", action="store_true",
        help="if it fails while other programs crowd the machine, run it once more alone",
    )
    running.add_argument(
        "--ticket", action="store_true",
        help="keep the job going when this command is cut off; get the result with wait",
    )
    _add_wait_for(running)
    running.add_argument("--quiet", action="store_true", help="print nothing but the command's output")
    running.add_argument("command", nargs="+")
    running.set_defaults(action=_run)

    wait = actions.add_parser("wait", help="wait for a job started with run --ticket")
    wait.add_argument("ticket", type=int)
    _add_wait_for(wait)
    wait.set_defaults(action=_wait)

    status = actions.add_parser("status", help="show the machine, running jobs and waiting jobs")
    status.add_argument("--json", action="store_true")
    status.set_defaults(action=_status)

    cancel = actions.add_parser("cancel", help="remove waiting jobs, end running jobs")
    cancel.add_argument("ids", type=int, nargs="+", metavar="id")
    cancel.set_defaults(action=_cancel)

    history = actions.add_parser("history", help="show ended jobs, newest first")
    history.add_argument("--label")
    history.add_argument("--limit", type=int, default=20)
    history.add_argument("--json", action="store_true")
    history.set_defaults(action=_history)

    config = actions.add_parser("config", help="work with the config file")
    checks = config.add_subparsers(required=True, metavar="action")
    check = checks.add_parser("check", help="validate the config file and show the values in use")
    check.set_defaults(action=_check_config)

    setup = actions.add_parser("setup", help="let Claude Code queue heavy commands by itself")
    change = setup.add_mutually_exclusive_group()
    change.add_argument("--apply", action="store_true", help="add the hook to its settings")
    change.add_argument("--remove", action="store_true", help="take the hook out again")
    setup.set_defaults(action=_setup)

    hook = actions.add_parser("hook", help="answer a coding agent's hook call (used by setup)")
    hook.add_argument("agent", choices=["claude-code"])
    hook.set_defaults(action=_hook)
    return parser


def _add_wait_for(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--wait-for", type=_seconds, metavar="TIME", default=TICKET_WAIT_S,
        help=f"how long to wait for a ticket's result (default {TICKET_WAIT_S:g}s)",
    )


def _setup(options: argparse.Namespace) -> int:
    path = agents.settings_path()
    try:
        settings = agents.read_settings(path)
        active = agents.has_hook(settings)
        changed = agents.without_hook(settings) if options.remove else agents.with_hook(settings)
    except (ValueError, TypeError, AttributeError) as error:
        raise ConfigError(f"cannot read {path}, so it was not changed: {error}") from error
    if not (options.apply or options.remove):
        print(f"Claude Code settings: {path}")
        print("hook: " + ("active" if active else "not there; add it with cpuplumber setup --apply"))
        print("It puts test and build commands into the queue. Your permission rules still apply.")
        return 0
    if active == options.apply:
        print("nothing to change")
        return 0
    backup = agents.save_settings(path, changed)
    print(f"changed {path}" + (f"; the old file is {backup}" if backup else ""))
    print("restart Claude Code sessions to use it")
    return 0


def _hook(options: argparse.Namespace) -> int:
    try:
        answer = agents.answer(json.load(sys.stdin))
    except (ValueError, TypeError, AttributeError):
        return 0
    if answer:
        _print_json(answer)
    return 0


def _run(options: argparse.Namespace) -> int:
    order = Order(
        command=options.command,
        label=options.label,
        priority=options.priority,
        memory_mb=options.memory,
        cpu=options.cpu,
        time_limit_s=options.time_limit,
        uses=dict(options.use),
        alone=options.alone,
        quiet=options.quiet,
        memory_limit_mb=options.memory_limit,
        recheck=options.recheck,
        restartable=options.restartable,
    )
    store = Store(state_dir())
    if options.ticket and not job_around_us(store):
        return _run_with_ticket(order, options.wait_for)
    return run(order, store, ConfigFile(config_path()))


def _run_with_ticket(order: Order, wait_s: float) -> int:
    load(config_path())

    def work(queued: Callable[[int], None]) -> int:
        try:
            return run(
                replace(order, on_queued=queued), Store(state_dir()), ConfigFile(config_path())
            )
        except EXPECTED_ERRORS as error:
            print(f"cpuplumber: {error}", file=sys.stderr)
            return QUEUE_ERROR_CODE

    ticket = tickets.start(state_dir(), work)
    if ticket.number is None:
        code = ticket.wait(TICKET_WAIT_S)
        _show_output(ticket)
        shutil.rmtree(ticket.folder, ignore_errors=True)
        return QUEUE_ERROR_CODE if code is None else code
    if not order.quiet:
        print(
            f"cpuplumber: ticket {ticket.number}: if this command is cut off, the job goes on; "
            f"get its result with: cpuplumber wait {ticket.number}",
            file=sys.stderr,
            flush=True,
        )
    return _result(ticket, wait_s)


def _wait(options: argparse.Namespace) -> int:
    ticket = tickets.find(state_dir(), options.ticket)
    if ticket is None:
        print(f"cpuplumber: no ticket {options.ticket}", file=sys.stderr)
        return QUEUE_ERROR_CODE
    return _result(ticket, options.wait_for)


def _result(ticket: tickets.Ticket, wait_s: float) -> int:
    try:
        code = ticket.wait(wait_s)
    except KeyboardInterrupt:
        print(
            f"\ncpuplumber: the job goes on; cpuplumber wait {ticket.number} gets its result, "
            f"cpuplumber cancel {ticket.number} ends it",
            file=sys.stderr,
        )
        return INTERRUPTED_CODE
    if code is None:
        print(
            f"cpuplumber: not finished yet ({_progress(ticket)}). This is not a failure, and "
            f"do not run the command again. Get the result with: cpuplumber wait {ticket.number}",
            file=sys.stderr,
        )
        return UNFINISHED_CODE
    _show_output(ticket)
    if ticket.lost:
        print("cpuplumber: the result is lost: the process that kept it died", file=sys.stderr)
    return code


def _progress(ticket: tickets.Ticket) -> str:
    with Store(state_dir()).transaction() as transaction:
        job = transaction.job(ticket.current_job() or 0)
    if job is None or job["state"] not in LIVE_STATES:
        return "between two runs"
    if job["state"] == "running":
        return f"running for {_span(time.time() - job['started_at'])}"
    if job["state"] == "granted":
        return "about to start"
    return f"waiting for {_span(time.time() - job['queued_at'])}: {job['reason']}"


def _show_output(ticket: tickets.Ticket) -> None:
    try:
        with open(ticket.output, "rb") as saved:
            shutil.copyfileobj(saved, sys.stdout.buffer)
        sys.stdout.flush()
    except FileNotFoundError:
        pass
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())


def _status(options: argparse.Namespace) -> int:
    config = load(config_path())
    store = Store(state_dir())
    advance(store, config, at_once=True)
    if _reading(store, config) is None:
        time.sleep(min(FIRST_SAMPLE_S, config.sample_s))
        advance(store, config, at_once=True)
    reading = _reading(store, config)
    with store.transaction() as transaction:
        jobs = transaction.jobs(*LIVE_STATES)
    if options.json:
        _print_json({"machine": asdict(reading) if reading else None, "jobs": _as_records(jobs)})
        return 0
    if reading:
        print(
            f"machine: CPU {reading.cpu_idle_pct:.0f}% idle, "
            f"memory {reading.memory_free_pct:.0f}% free, "
            f"swapping out {reading.swap_out_mb_per_s:.1f} MB/s"
        )
    else:
        print("machine: no fresh reading")
    now = time.time()
    for job in jobs:
        print(_status_line(job, now, config))
    if not jobs:
        print("no jobs")
    return 0


def _reading(store: Store, config: Config):
    with store.transaction() as transaction:
        return smoothed(transaction.readings(), time.time(), config.policy.reading_fresh_s)


def _status_line(job: Row, now: float, config: Config) -> str:
    head = f"{job['id']:>5}  {job['state']:<8} {_printable(job['label']):<20}"
    if job["state"] == "running":
        used = f"{job['used_mb'] or 0:.0f} of {job['reserved_mb']:.0f} MB"
        return f"{head} {_span(now - job['started_at'])}, {used}"
    waited = now - job["queued_at"]
    late = " WAITING LONG" if config.warn_wait_s and waited >= config.warn_wait_s else ""
    return f"{head} {_span(waited)}{late}, {job['reason'] or 'about to start'}"


def _cancel(options: argparse.Namespace) -> int:
    missing = []
    with Store(state_dir()).transaction() as transaction:
        for asked in options.ids:
            ticket = tickets.find(state_dir(), asked)
            job_id = (ticket and ticket.current_job()) or asked
            waiting = transaction.update(
                job_id,
                ("waiting", "granted"),
                state="cancelled",
                ended_at=time.time(),
                reason="cancelled",
            )
            if not waiting and not transaction.update(job_id, ("running",), cancel_asked=1):
                missing.append(asked)
        ask_for_plan(transaction)
    for job_id in missing:
        print(f"cpuplumber: no live job {job_id}", file=sys.stderr)
    return 1 if missing else 0


def _history(options: argparse.Namespace) -> int:
    with Store(state_dir()).transaction() as transaction:
        jobs = transaction.ended(max(0, options.limit), options.label)
    if options.json:
        _print_json(_as_records(jobs))
        return 0
    for job in jobs:
        ended = time.strftime("%Y-%m-%d %H:%M", time.localtime(job["ended_at"]))
        code = "" if job["exit_code"] is None else f"exit {job['exit_code']}"
        waited = _span((job["started_at"] or job["ended_at"]) - job["queued_at"])
        use = "" if job["peak_mb"] is None else (
            f"ran {_span(job['duration_s'])}, peak {job['peak_mb']:.0f} MB, "
            f"{job['average_cpu']:.1f} cores"
        )
        print(
            f"{job['id']:>5}  {ended}  {job['state']:<9} {code:<8} "
            f"{_printable(job['label']):<20} waited {waited}  {use}".rstrip()
        )
    return 0


def _check_config(options: argparse.Namespace) -> int:
    path = config_path()
    config = load(path)
    print(f"config: {path}" + ("" if path.exists() else " (not there; defaults in use)"))
    print(f"state:  {state_dir()}")
    values = asdict(config)
    rules = values.pop("rules")
    policy = values.pop("policy")
    for name, value in {**policy, **values}.items():
        print(f"{name} = {value}")
    for rule in rules:
        print("rule: " + ", ".join(f"{k}={v}" for k, v in rule.items() if v not in (None, {})))
    return 0


def _as_records(jobs: list[Row]) -> list[dict[str, object]]:
    return [{name: job[name] for name in SHOWN} for job in jobs]


def _print_json(value: object) -> None:
    json.dump(value, sys.stdout, indent=2)
    print()


def _printable(text: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in text)


def _span(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m{seconds % 60:02}s"
    return f"{seconds // 3600}h{seconds % 3600 // 60:02}m"


def _measure(text: str, units: dict[str, int]) -> float:
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([A-Za-z]*)", text)
    if not match or match[2].upper() not in units:
        raise argparse.ArgumentTypeError(f"cannot read {text!r}")
    return float(match[1]) * units[match[2].upper()]


def _memory_mb(text: str) -> float:
    return _measure(text, MEMORY_UNITS)


def _seconds(text: str) -> float:
    return _measure(text, TIME_UNITS)


def _amount(text: str) -> float:
    return _measure(text, {"": 1})


def _priority(text: str) -> int:
    if not re.fullmatch(r"[0-9]", text):
        raise argparse.ArgumentTypeError("priority is a whole number from 0 to 9")
    return int(text)


def _use(text: str) -> tuple[str, int]:
    name, _, count = text.partition("=")
    if not name or count and not re.fullmatch(r"[1-9]\d{0,8}", count):
        raise argparse.ArgumentTypeError(f"cannot read {text!r}; write NAME or NAME=COUNT")
    return name, int(count or 1)
