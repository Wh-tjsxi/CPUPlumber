# Changelog

## 0.3.1 (2026-12-25)

Fixed: the Claude Code hook did not queue a test or build command that followed other
commands, as in `ls; npm test`. Real agents often write that.

A job that may start but has not yet is shown as "about to start".

Added `bench/agents.py` (real Claude Code agents), `bench/memory.py` (a machine that
really runs out of memory, also in CI) and results for Python, Rust and Go projects.

## 0.3.0 (2026-12-25)

Added `run --ticket` and `wait`. The job goes on when an agent's tool cuts the
command off, and `cpuplumber wait` returns its output and exit code. The Claude Code
hook uses it for simple commands.

## 0.2.0 (2026-12-24)

Renamed from fitqueue to CPUPlumber. The command is now `cpuplumber`.

Added a benchmark (`bench/contention.py`, results in `docs/BENCHMARKS.md`), a
demo script (`bench/demo.sh`), `llms.txt` and `AGENTS.md`.

Added an npm package. It holds the same Python code and needs Python 3.11 or
newer.

When a job fails, CPUPlumber now says whether other programs crowded the machine
during the run. `--recheck` runs such a failure once more, alone.

Added `--restartable`: when memory runs out, the newest such job is stopped and
queued again in its old place.

Added `--memory-limit`, and `cpuplumber setup` for a Claude Code hook that queues
heavy commands.

Fixed: the CPU of a job that had just ended was counted as other programs' load,
so the next jobs started late.

## 0.1.0 (2026-12-13)

First version: `run`, `status`, `cancel`, `history` and `config check`.
