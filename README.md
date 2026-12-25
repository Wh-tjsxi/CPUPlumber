# CPUPlumber

[![tests](https://github.com/Wh-tjsxi/CPUPlumber/actions/workflows/tests.yml/badge.svg)](https://github.com/Wh-tjsxi/CPUPlumber/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)
![macOS | Linux](https://img.shields.io/badge/platform-macOS%20%7C%20Linux-lightgrey.svg)

**Five AI agents, one laptop, every build at once. CPUPlumber keeps the pipes
from clogging.**

CPUPlumber is a command-line **job queue for one computer**. It stops CPU
contention and memory overload when **parallel AI coding agents** (Claude Code,
Codex, Cursor and others), git worktrees, **builds and tests** all start heavy
commands at the same time. Put `cpuplumber run --` in front of a heavy command:
it waits until there is measured room (idle CPU, free memory, no swapping), runs
the command, and returns its exit code.

For developers who run several coding agents or worktrees side by side on one
laptop, workstation or server. Any number of terminals, scripts and agents share
one queue. No daemon, no root, standard library only. macOS and Linux.

If it keeps your machine usable, a star helps other people running agents find it.

## Demo

A real run ([`bench/demo.sh`](bench/demo.sh), transcript unedited in
[`bench/results/`](bench/results/demo-transcript-2026-12-22.txt)): three agents
start a 4-core test job at the same moment. One starts; the others wait, each
with a reason, and run in turn.

```console
$ cpuplumber run --label agent-1-tests --cpu 4 -- python3 bench/contention.py job --workers 4 --rounds 150000000 &
$ cpuplumber run --label agent-2-tests --cpu 4 -- python3 bench/contention.py job --workers 4 --rounds 150000000 &
$ cpuplumber run --label agent-3-tests --cpu 4 -- python3 bench/contention.py job --workers 4 --rounds 150000000 &
cpuplumber: job 1 (agent-3-tests) started: reserved 2048 MB (the default, no past runs) and 4.0 cores
cpuplumber: job 3 (agent-2-tests) waits: needs 2048 MB, room for 1229 MB; needs 4.0 cores, room for 0.8
cpuplumber: job 2 (agent-1-tests) waits: needs 2048 MB, room for 1229 MB; needs 4.0 cores, room for 0.8

$ cpuplumber status
machine: CPU 73% idle, memory 45% free, swapping out 0.0 MB/s
    1  running  agent-3-tests        2s, 143 of 2048 MB
    2  waiting  agent-1-tests        3s, needs 2048 MB, room for 1371 MB
    3  waiting  agent-2-tests        3s, needs 2048 MB, room for 1371 MB
cpuplumber: job 2 (agent-1-tests) started: reserved 2048 MB (the default, no past runs) and 4.0 cores
cpuplumber: job 3 (agent-2-tests) started: reserved 2048 MB (the default, no past runs) and 4.0 cores

$ cpuplumber history
    3  2026-12-22 16:22  done      exit 0   agent-2-tests        waited 14s  ran 6s, peak 143 MB, 3.8 cores
    2  2026-12-22 16:22  done      exit 0   agent-1-tests        waited 7s  ran 6s, peak 142 MB, 3.9 cores
    1  2026-12-22 16:22  done      exit 0   agent-3-tests        waited 1s  ran 6s, peak 143 MB, 3.8 cores
```

## Measured

Six jobs, each 4 CPU-bound processes, started at the same moment on an Apple M1
Pro (10 cores, 16 GB, macOS 27.2.1). n = 3 runs each; median, with the range in
brackets. Method, raw data and one-command rerun:
[docs/BENCHMARKS.md](docs/BENCHMARKS.md).

| | All at once | Through CPUPlumber |
| --- | --- | --- |
| A small interactive task, slowdown vs idle (median) | 1.68x (1.56–2.08) | **1.05x** (1.04–1.05) |
| Same, 95th percentile | 3.08x (2.86–3.11) | **1.98x** (1.32–2.36) |
| First job finished | 12.6 s (12.0–13.2) | **6.2 s** (5.9–6.2) |
| All six finished | **12.6 s** (12.4–13.4) | 29.3 s (28.8–29.5) |
| Failed jobs | 0 of 18 | 0 of 18 |

**The trade:** the machine stays responsive and the first agent gets its answer
twice as soon, but on pure CPU work everything together finishes later.
CPUPlumber is not a speed-up tool. Memory pressure and swapping, which it is
built to prevent, were **not** measured yet; see
[what was not measured](docs/BENCHMARKS.md#not-measured).

## Install

Needs Python 3.11 or newer and nothing else.

```sh
pipx install git+https://github.com/Wh-tjsxi/CPUPlumber
```

With npm (it still needs Python 3.11 or newer):

```sh
npm install -g github:Wh-tjsxi/CPUPlumber
```

Not on PyPI or the npm registry yet. `pip install git+https://github.com/Wh-tjsxi/CPUPlumber` in a
virtual environment works too.

## 60 seconds

```sh
cpuplumber run -- make test                          # waits for room, then runs
cpuplumber run --priority 1 -- ./release-check.sh    # more urgent: 0 first, 9 last
cpuplumber run --memory 6G --cpu 4 -- ./big-build.sh # say what it needs
cpuplumber run --time-limit 30m -- ./flaky.sh        # end it, and all it started, after 30 min

cpuplumber status        # the machine, what runs, what waits and why
cpuplumber cancel 12     # remove a waiting job or end a running one
cpuplumber history       # past jobs with wait, duration, peak memory and CPU
```

The first run of a command reserves 2 GB and 1 core. CPUPlumber measures it, and
later runs of the same command reserve what it really used plus a margin.

## For AI coding agents

Paste this into your project's `AGENTS.md`, `CLAUDE.md` or rules file
(Claude Code, Codex, Cursor or any agent that runs shell commands):

```md
Run heavy commands (builds, full test suites, type checks) through the queue:
`cpuplumber run -- <command>`
Run quick commands directly. The exit code is the command's own. The command may
wait before it starts, so run it in the background or with a long time limit.
If it waits, read the reason with `cpuplumber status`. Do not go around the queue.
```

- **Waiting counts towards the agent's own time limit.** If the agent's tool ends
  `cpuplumber` while it waits, the job loses its place.
- **Sandboxes:** the agent must be able to write to `~/.local/state/cpuplumber`.
- **It is voluntary.** A command started without `cpuplumber` is not held back. Its
  load still shows in the readings, so queued jobs wait for it.
- **Machine-readable:** `cpuplumber status --json` and `cpuplumber history --json`.
- **One worktree per agent is fine.** All agents of one user share one queue,
  whatever folder they run in.

A short summary for tools that read [llms.txt](llms.txt) is at the repository
root. [AGENTS.md](AGENTS.md) is for agents working on CPUPlumber itself.

## When to use it

- Several coding agents (Claude Code, Codex, Cursor and others) or git worktrees
  run builds and tests on one laptop, workstation or server.
- Your machine runs out of memory or swaps when heavy commands overlap.
- One at a time is too slow, and a fixed number of slots is wrong because the
  jobs differ in size.
- Some jobs share one thing, such as a phone, a port or a licence.
- You want the computer to stay usable while that happens.

## When to use something else

- You want the fastest total time for pure CPU work and do not mind a slow
  machine meanwhile: run it all at once (see [Measured](#measured)).
- You want agents to call a tool over MCP, or get a task handle back while a long
  job runs: [Agent Task Queue](https://github.com/block/agent-task-queue).
- You want logs, retries or jobs that depend on each other:
  [qex](https://github.com/stephenc/qex) or
  [pueue](https://github.com/Nukesor/pueue).
- You have several machines: [Slurm](https://slurm.schedmd.com/). CPUPlumber runs
  jobs only on the computer it is started on.
- You need a hard memory or CPU cap, or a sandbox: containers or cgroups.
- You use Windows. It is not supported.
- Your commands are short and light. Run them directly.

## Compared with other tools

Look at [qex](https://github.com/stephenc/qex) first. It is the closest, solves
the same problem and has many more features. Rows for queue tools were read from
each project's own pages on 13 December 2026; the rows for make, xargs, nice and
cpulimit from their manuals and README on 22 December 2026. None of them was run
for this comparison.

| Tool | What it does | Use it instead when |
| --- | --- | --- |
| [qex](https://github.com/stephenc/qex) | Queue for one machine with CPU and memory budgets, learned memory claims, priorities, locks, counted pools, time limits, retries and pipelines | You want background jobs with logs, retries, dependencies, GPUs or a single binary |
| [Agent Task Queue](https://github.com/block/agent-task-queue) | MCP server and command line; first in, first out, with a set number of jobs per named queue | Your agents use MCP, or a set number of jobs at once is enough |
| [pueue](https://github.com/Nukesor/pueue) | Daemon with groups, a parallel limit per group, dependencies and kept logs | You want to manage long-running tasks by hand |
| [task-spooler](https://github.com/justanhduc/task-spooler) | Slots, dependencies and free-GPU allocation | You queue GPU jobs |
| [nq](https://github.com/leahneukirchen/nq) | Runs jobs one after another, no daemon | One at a time is enough |
| [GNU parallel](https://www.gnu.org/software/parallel/parallel.html) | Runs many inputs through one command; `--memfree`, `--noswap` and `--load` hold back new jobs | One script starts all the work |
| [GNU make](https://www.gnu.org/software/make/manual/html_node/Parallel.html) `-j` / `-l` | Runs up to N recipes at once; `-l N` starts no new job while the load average is above N | One `make` owns all the work. Separate agents each running `make -j` do not see each other |
| [xargs](https://man7.org/linux/man-pages/man1/xargs.1.html) `-P` | Runs at most N commands at once | A fixed number fits, from one script |
| [nice](https://man7.org/linux/man-pages/man1/nice.1.html) | Starts a command at a lower scheduling priority; it still starts at once and uses all the memory it wants | You only want background work to yield the CPU |
| [cpulimit](https://github.com/opsengine/cpulimit) | Caps one process's CPU percentage by pausing and resuming it (SIGSTOP and SIGCONT) | You want a ceiling on one known process |
| [Slurm](https://slurm.schedmd.com/sched_config.html) | Cluster scheduler with priorities and backfill | You have a cluster |
| CI runners ([GitHub Actions](https://docs.github.com/en/actions) and others) | Run builds and tests on other machines | The work can leave your computer |

What CPUPlumber does that we did not find in qex 0.33: it admits on measured idle
CPU rather than claims alone, reads swap-out activity on macOS too, raises the
priority of jobs that wait, and lets a job overtake only when it should delay
nobody ahead (by default qex lets two jobs pass).

## How it decides

```mermaid
flowchart LR
    A[cpuplumber run] --> Q[Queue<br/>priority, then age]
    M[CPU idle<br/>memory free<br/>swap rate] --> P{Planner}
    H[Past runs<br/>peak, CPU, duration] --> P
    Q --> P
    P -- fits now --> R[Run and measure]
    P -- does not fit --> W[Wait, with a reason]
    W --> Q
    R --> H
```

- **Room is measured.** Nothing starts below 25% free memory, below 25% idle
  CPU, or while the machine swaps. Load average is not used.
- **Big jobs get their turn.** A job moves up one level for every 15 minutes it
  waits. A small job may pass a blocked one only when, by past durations, that
  delays nobody ahead of it.
- **Scarce things are counted.** List a phone, a licence or a port in the config
  and ask for it with `--use`. `--alone` runs a job with no other CPUPlumber job.

[DESIGN.md](DESIGN.md) has the states, rules and guarantees.

## Config

Optional: `~/.config/cpuplumber/config.toml`. Check it with
`cpuplumber config check`. Waiting jobs pick up edits by themselves.

```toml
[machine]
memory_free_floor_pct = 30

[resources]
phone = 1
licence = 3

[[rule]]
match = "deploy-*"
priority = 1
uses = { phone = 1 }

[[rule]]
match = "nightly"
priority = 8
time_limit_s = 7200
```

The first rule whose `match` fits the job's label applies. The label is
`--label`, or the command's name. Options on the command line win over rules.

| Section | Name | Default | Meaning |
| --- | --- | --- | --- |
| `machine` | `cpu_idle_floor_pct` | 25 | Start nothing when less CPU is idle |
| | `memory_free_floor_pct` | 25 | Start nothing when less memory is free |
| | `max_swap_out_mb_per_s` | 1.6 | Start nothing above this swap-out rate |
| | `max_jobs` | 0 | Most jobs at once; 0 is no limit |
| | `sample_s` | 5 | Seconds between readings |
| `queue` | `aging_s` | 900 | Waiting time that earns one priority level |
| | `warn_wait_s` | 1200 | Warn when a job waits longer; 0 is never |
| | `waiter_silent_s` | 30 | Pass over a waiter that stops responding |
| | `kill_grace_s` | 5 | Time between the polite and the hard signal |
| | `history_kept` | 5000 | Ended jobs to remember |
| `defaults` | `priority` | 5 | 0 is first, 9 is last |
| | `memory_mb` | 2048 | Reserved when nothing is known |
| | `label_memory_floor_mb` | 1024 | Least reserved when only the label is known |
| | `cpu` | 1 | Cores reserved when nothing is known |
| | `duration_s` | 3600 | Assumed when planning, when nothing is known |
| | `time_limit_s` | 0 | End jobs after this; 0 is never |
| `resources` | any name | | How many units exist |
| `rule` | `match`, `priority`, `memory_mb`, `cpu`, `time_limit_s`, `alone`, `uses` | | Values for matching labels |

State lives in `~/.local/state/cpuplumber`. `CPUPLUMBER_CONFIG` and
`CPUPLUMBER_STATE_DIR` move the two. Jobs share a queue only if they share the
state folder.

## Exit codes

The command's own code, or 128 plus the signal that ended it. CPUPlumber itself
uses 124 for the time limit, 125 for a cancelled job or a queue problem, 126 and
127 for a command that cannot run or does not exist.

## FAQ

**Does it make my builds faster?** Not by itself. In the [measurement
above](#measured) the first job finished twice as soon, but all six together
took longer than starting them at once. What it buys is a usable machine and,
by design, no overlapping memory spikes.

**Do I need a daemon, root or a service?** No. Each `cpuplumber run` waits for
its own turn; they coordinate through a SQLite file and kernel file locks in
`~/.local/state/cpuplumber`.

**What happens if I kill it, or the agent's tool times out?** A waiting job
leaves the queue. A running job's command, and every process it started, is
ended by a small guard process. The tests cover both.

**Does it store my commands?** It stores a hash of the label and arguments, not
the arguments, since they may hold secrets.

**Does it limit a job that uses more than it reserved?** No. It is a queue, not
a fence. Use containers or cgroups for hard limits.

**Does it work inside Docker or a dev container?** It reads the host's memory and
CPU, not the container's limits. Give `--memory` and `--cpu` for work handed to
a container engine.

**Has it been tested with Claude Code or Codex?** The agent snippet is plain
shell, and its exit codes and waiting behaviour are covered by tests. No
measurement of agents using it has been published yet.

**Windows?** Not supported.

## Limits

- It is a queue, not a fence. A running job may use more than it reserved.
- It cannot see work a job hands to another service, such as a container engine.
  Give `--memory` and `--cpu` for those.
- When a job ends, CPUPlumber ends every process it saw the job start, build
  daemons included. It may miss a process that detached between two samples.
- A job never reads from the terminal. Pipes and files work as input.
- Ctrl-Z stops `cpuplumber`, not the command.
- Inside a job, `cpuplumber run` starts its command at once, as part of the outer
  job. Only `--use` is checked; a time limit there is ignored.
- If other programs keep the machine under its floors, jobs wait as long as that
  lasts. `status` says so.
- In a Linux container it reads the host's memory and CPU, not the container's
  limits.
- Keep the state folder on a local disk. One queue serves one user.
- It is young (0.1). The 70 tests pass on macOS and Linux with Python 3.11 and
  3.13 in [CI](.github/workflows/tests.yml), but it has mostly run small jobs so
  far, and only the CPU benchmark above has been measured.

Planned: running jobs on other machines over ssh. It was left out to keep the
first version small.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Bug reports with `cpuplumber status
--json` output are the most useful.

If CPUPlumber saved your laptop from five parallel builds, star the repo so
others running AI coding agents can find it.

## License

[MIT](LICENSE)
