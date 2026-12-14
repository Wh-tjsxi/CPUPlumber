# CPUPlumber

**Five AI agents, one laptop, every build at once. CPUPlumber keeps the pipes
from clogging.**

CPUPlumber is a command-line job queue for one computer. It stops parallel
builds, test suites and AI coding agents from overloading the machine.

Put `cpuplumber run --` in front of a heavy command. It waits until there is
measured room (idle CPU, free memory, no swapping), then runs the command and
returns its exit code. Any number of terminals, scripts and agents share one
queue. No daemon. macOS and Linux.

Early version (0.1): tested on macOS and Linux, not yet proven by wide use.

## Install

Needs Python 3.11 or newer and nothing else.

```sh
pipx install git+https://github.com/Wh-tjsxi/CPUPlumber
```

## When to use it

- Several coding agents (Claude Code, Codex, Cursor and others) or git worktrees
  run builds and tests on one laptop, workstation or server.
- Your machine runs out of memory or swaps when heavy commands overlap.
- One at a time is too slow, and a fixed number of slots is wrong because the
  jobs differ in size.
- Some jobs share one thing, such as a phone, a port or a licence.

## When to use something else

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

[Other tools](#other-tools) compares them.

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

## For coding agents

Paste this into your project's `AGENTS.md`, `CLAUDE.md` or rules file:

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

## Other tools

Look at [qex](https://github.com/stephenc/qex) first. It is the closest, solves
the same problem and has many more features. Read from each project's own pages
on 13 December 2026; none of them was run for this comparison.

| Tool | What it does | Use it instead when |
| --- | --- | --- |
| [qex](https://github.com/stephenc/qex) | Queue for one machine with CPU and memory budgets, learned memory claims, priorities, locks, counted pools, time limits, retries and pipelines | You want background jobs with logs, retries, dependencies, GPUs or a single binary |
| [Agent Task Queue](https://github.com/block/agent-task-queue) | MCP server and command line; first in, first out, with a set number of jobs per named queue | Your agents use MCP, or a set number of jobs at once is enough |
| [pueue](https://github.com/Nukesor/pueue) | Daemon with groups, a parallel limit per group, dependencies and kept logs | You want to manage long-running tasks by hand |
| [task-spooler](https://github.com/justanhduc/task-spooler) | Slots, dependencies and free-GPU allocation | You queue GPU jobs |
| [nq](https://github.com/leahneukirchen/nq) | Runs jobs one after another, no daemon | One at a time is enough |
| [GNU parallel](https://www.gnu.org/software/parallel/parallel.html) | Runs many inputs through one command; `--memfree`, `--noswap` and `--load` hold back new jobs | One script starts all the work |
| [Slurm](https://slurm.schedmd.com/sched_config.html) | Cluster scheduler with priorities and backfill | You have a cluster |

What CPUPlumber does that we did not find in qex 0.33: it admits on measured idle
CPU rather than claims alone, reads swap-out activity on macOS too, raises the
priority of jobs that wait, and lets a job overtake only when it should delay
nobody ahead (by default qex lets two jobs pass).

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
- It is young. The tests pass on macOS and Linux, but it has mostly run small
  jobs so far, and no speed comparison has been measured.

Planned: running jobs on other machines over ssh. It was left out to keep the
first version small.

## License

[MIT](LICENSE)
