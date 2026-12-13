# fitqueue

Put `fitqueue run --` in front of a heavy command. It waits until your machine
has measured room for it, then runs it and returns its exit code.

Any number of terminals, scripts and coding agents can do this at once. They
share one queue, with no daemon to look after. macOS and Linux.

## Install

Needs Python 3.11 or newer and nothing else.

```sh
pipx install git+https://github.com/Wh-tjsxi/fitqueue
```

## 60 seconds

```sh
fitqueue run -- make test                          # waits for room, then runs
fitqueue run --priority 1 -- ./release-check.sh    # more urgent: 0 first, 9 last
fitqueue run --memory 6G --cpu 4 -- ./big-build.sh # say what it needs
fitqueue run --time-limit 30m -- ./flaky.sh        # end it, and all it started, after 30 min

fitqueue status        # the machine, what runs, what waits and why
fitqueue cancel 12     # remove a waiting job or end a running one
fitqueue history       # past jobs with wait, duration, peak memory and CPU
```

The first run of a command reserves 2 GB and 1 core. fitqueue measures it, and
later runs of the same command reserve what it really used plus a margin.

## How it decides

```mermaid
flowchart LR
    A[fitqueue run] --> Q[Queue<br/>priority, then age]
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
  and ask for it with `--use`. `--alone` runs a job with no other fitqueue job.

[DESIGN.md](DESIGN.md) has the states, rules and guarantees.

## Config

Optional: `~/.config/fitqueue/config.toml`. Check it with
`fitqueue config check`. Waiting jobs pick up edits by themselves.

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

State lives in `~/.local/state/fitqueue`. `FITQUEUE_CONFIG` and
`FITQUEUE_STATE_DIR` move the two. Jobs share a queue only if they share the
state folder.

## Exit codes

The command's own code, or 128 plus the signal that ended it. fitqueue itself
uses 124 for the time limit, 125 for a cancelled job or a queue problem, 126 and
127 for a command that cannot run or does not exist.

## Other tools

Look at [qex](https://github.com/stephenc/qex) first. It is the closest, solves
the same problem and has many more features. Read from each project's own pages
on 13 December 2026; none of them was run for this comparison.

| Tool | What it does | Use it instead when |
| --- | --- | --- |
| [qex](https://github.com/stephenc/qex) | Queue for one machine with CPU and memory budgets, learned memory claims, priorities, locks, counted pools, time limits, retries and pipelines | You want background jobs with logs, retries, dependencies, GPUs or a single binary |
| [pueue](https://github.com/Nukesor/pueue) | Daemon with groups, a parallel limit per group, dependencies and kept logs | You want to manage long-running tasks by hand |
| [task-spooler](https://github.com/justanhduc/task-spooler) | Slots, dependencies and free-GPU allocation | You queue GPU jobs |
| [nq](https://github.com/leahneukirchen/nq) | Runs jobs one after another, no daemon | One at a time is enough |
| [GNU parallel](https://www.gnu.org/software/parallel/parallel.html) | Runs many inputs through one command; `--memfree`, `--noswap` and `--load` hold back new jobs | One script starts all the work |
| [Slurm](https://slurm.schedmd.com/sched_config.html) | Cluster scheduler with priorities and backfill | You have a cluster |

What fitqueue does that we did not find in qex 0.33: it admits on measured idle
CPU rather than claims alone, reads swap-out activity on macOS too, raises the
priority of jobs that wait, and lets a job overtake only when it should delay
nobody ahead (by default qex lets two jobs pass).

## Limits

- It is a queue, not a fence. A running job may use more than it reserved.
- It cannot see work a job hands to another service, such as a container engine.
  Give `--memory` and `--cpu` for those.
- When a job ends, fitqueue ends every process it saw the job start, build
  daemons included. It may miss a process that detached between two samples.
- A job never reads from the terminal. Pipes and files work as input.
- Ctrl-Z stops `fitqueue`, not the command.
- Inside a job, `fitqueue run` starts its command at once, as part of the outer
  job. Only `--use` is checked; a time limit there is ignored.
- If other programs keep the machine under its floors, jobs wait as long as that
  lasts. `status` says so.
- In a Linux container it reads the host's memory and CPU, not the container's
  limits.
- Keep the state folder on a local disk. One queue serves one user.
- Linux support is written and unit tested with sample files, but has not been
  run on Linux yet.

Planned: running jobs on other machines over ssh. It was left out to keep the
first version small.

## License

[MIT](LICENSE)
