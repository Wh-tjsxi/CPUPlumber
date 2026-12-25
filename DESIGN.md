# Design

CPUPlumber decides when a command may start on a busy machine. Each
`cpuplumber run` process waits for its own turn, runs its own command and stays
until the command ends. There is no daemon.

## Inputs

| Input | Source |
| --- | --- |
| Requests | `cpuplumber run` options, then matching config rules, then history, then defaults |
| Readings | CPU idle, memory free and swap-out rate, taken from kernel counters and shared by all waiters |
| Running jobs | What each one reserved, what it uses now, when it should end |
| History | Peak memory, average CPU, duration and ending of past runs |
| Time | Wall clock for waiting and ages, monotonic clock for time limits |

## States of a job

```mermaid
stateDiagram-v2
    [*] --> waiting: run
    waiting --> granted: planner says start
    granted --> waiting: not taken in time
    granted --> running: its process starts the command
    running --> done: the command ended
    running --> timed_out: the time limit passed
    running --> over_memory: the memory limit passed
    running --> displaced: memory ran out
    waiting --> cancelled: cancel or a signal
    granted --> cancelled: cancel or a signal
    running --> cancelled: cancel
    waiting --> lost: its process died
    granted --> lost: its process died
    running --> lost: its process died
    done --> [*]
    timed_out --> [*]
    over_memory --> [*]
    displaced --> [*]
    cancelled --> [*]
    lost --> [*]
```

A signal sent to a running `cpuplumber run` is passed to the command. The job is
then `done` with the command's own exit code.

## The planner

`planner.plan` is a pure function. It does no I/O and reads no clock.

1. Order the queue by effective priority, then by time queued. A job gains one
   level for each `aging_s` it has waited, down to 0.
2. Work out the room: measured free memory and idle CPU above the floors,
   minus what running jobs reserved and do not use yet.
   A reading covers a stretch of time, so each CPUPlumber job counts in it only
   for the part it was running. The CPU of a job that has ended since is given
   back: it is free now, and it was never another program's.
   CPU is shared: a CPUPlumber job counts for half the cores it reserved or uses,
   and other programs count in full. Too little CPU makes jobs slower, too little
   memory can stop the machine, so memory is never shared.
3. Take each job in order. Find the earliest moment it fits for its whole
   expected duration, given when running jobs should end and what earlier jobs
   in the order have been promised.
4. If that moment is now, start it. If not, promise it that slot and go on.

Step 4 is conservative backfilling: a small job passes a blocked big one only
if it does not move the slot of any job ahead of it. Memory, CPU, job count and
every named resource go through the same calculation.

## Invariants

Tests check each of these.

1. Each started job fits the room left by the running jobs and by those started
   before it. One exception: a job with no other CPUPlumber job beside it may
   start when it needs more than the room, as long as the machine is above its
   floors. Otherwise it would wait forever.
2. Nothing starts without a fresh reading, below a floor, or while swapping. The
   CPU floor is for the load of other programs: CPUPlumber's own jobs may go below it.
3. A named resource is never used beyond its count.
4. A job marked `alone` never overlaps another.
5. A started job does not delay an earlier one, by the estimates known then.
6. Every job starts in the end if running jobs end and the machine has room.
   Once a job has waited `aging_s`, a later job may start only if it fits beside
   it for good, so wrong time estimates cannot starve it.
7. The same input gives the same plan, in whatever order the queue is listed.
8. A command starts only after its record is saved, and at most once for each
   record. Only `--recheck` and `--restartable` make a second record.
9. CPUPlumber signals only processes it started or saw descend from one it
   started, matched by pid and start time.

## Judging a failure

A test can fail because the code is wrong or because the machine was too busy.
While a job runs, its process measures the whole machine and the job's own
processes over the same moments. `crowding.judge` is a pure function of these
samples.

1. A moment is short of CPU when less than 10% is idle and programs outside the
   job use at least 20% of the cores. A job that fills the CPU by itself is not
   crowded.
2. A run is crowded when it was short of CPU, or the machine was swapping above
   `max_swap_out_mb_per_s`, for at least 20% of the time measured.
3. CPU time of children that ended between two samples is added to the job's own
   use, as far as the kernel reports it. It is never blamed on others.
4. When a job fails or passes its time limit, one line says whether the run was
   crowded. A run too short to measure gets no verdict.
5. With `--recheck`, a crowded failure is queued once more as `alone`, and that
   run's exit code is the answer. A job that was cancelled, got a signal or went
   over its memory limit is not run again.

The verdict is evidence, not proof. A test that passes alone may still be flaky
for another reason.

With `--memory-limit`, a job whose processes together hold more than the limit
is ended and becomes `over_memory`. It is checked about once a second, so a
short spike can pass unseen.

## When memory runs out anyway

Room is measured before a start, but a job may grow later. `planner.job_to_stop`
is a pure function that picks a job to stop.

1. It acts only when free memory is below half of `memory_free_floor_pct` and the
   machine swaps out faster than `max_swap_out_mb_per_s`.
2. It picks the newest running job that was started with `--restartable`. It
   never picks the only running job.
3. After a stop, the next one needs a reading that began after it.
4. The stopped job becomes `displaced`. The same command is queued again as a new
   job with the old queueing time, so it keeps its place.
5. After 3 restarts a command is no longer restartable, so it can finish.

## Tickets

A coding agent ends a command that takes too long, and then a waiting job would
lose its place. With `run --ticket` the job does not belong to that command.

1. A separate process, the keeper, waits, runs the command and saves its output
   and exit code. It ends with the job, so nothing stays in the background.
2. The number of the ticket is the number of its first job. It is shown before
   the wait begins, so an agent that is cut off still knows it.
3. `run --ticket` and `wait` return when the job has ended, or after
   `--wait-for`. The code is then 75, which never means that the job passed.
4. Only `cancel` or a signal to the job ends it. Ctrl-C ends the waiting. A
   ticket stands for the second run of `--recheck` and `--restartable` too.
5. The keeper holds a kernel file lock. When the lock is free and no exit code
   was saved, the job is lost and the code is 125.
6. Output is saved in a folder only the user can read. The newest 100 ended
   tickets are kept. Several agents may clear old ones at the same moment.
7. The Claude Code hook uses tickets only when nothing after the command depends
   on its result. In `npm test | tee log && git push` the pipe would hide code 75.
   A pipe is fine when the agent still reads "not finished yet": into `tail`,
   `head`, `tee` or `cat`, with errors not sent elsewhere. `grep` could drop it.
8. The hook queues the first test or build command, also after other commands, as
   in `ls; npm test`. Real agents write that often. It leaves the whole line alone
   when it cannot tell where a command starts: after a subshell, `$(...)`, a
   comment or a job in the background.

## Surviving accidents

| Accident | What happens |
| --- | --- |
| Two starts at the same instant | Plans are made inside one SQLite write transaction |
| A waiter is killed | It held a kernel file lock; the next plan sees the lock is free and drops the job |
| A stale lock | Cannot happen: the kernel releases the lock when the process dies |
| A reused pid | Waiters are known by lock, not pid. Commands are matched by pid and start time |
| A runner is killed with `-9` | A small guard process sees its pipe close and ends the command's processes |
| Runner and guard are both killed | The next `run` or `status` ends what is left of the command |
| A killed runner, before the command started | The command waits for a go byte; it exits when the pipe closes |
| An agent gives up on `run --ticket` | The keeper is in its own session, so the job goes on |
| A waiter is frozen | It stops being planned for after `waiter_silent_s`; a grant it holds goes back |
| A laptop sleeps | Old readings are ignored. Time limits do not count sleep |
| A crash while saving | SQLite rolls back |

## Learning

The key is a hash of the label and the exact arguments. The arguments
themselves are not stored, since they may hold secrets.

- Memory: the largest peak among recent runs, times a margin. The margin starts
  at 120%. It rises by 20 points, to 160% at most, when a run is killed with
  signal 9 or memory falls under the floor during it. It falls by 10 points, to
  110% at least, after 5 clean runs in a row.
- "Recent" reaches back over 3 successful runs, so a quick failure cannot hide
  the true size.
- CPU: the highest average among those runs.
- Duration: the longest of those runs.
- With no history for the exact command, an explicit `--label` uses the recent
  runs of that label, at least `label_memory_floor_mb`. Then come the defaults.

## Rules kept, changed and dropped

This tool generalises a private shell queue that ran thousands of jobs.

| Rule there | Here | Why |
| --- | --- | --- |
| Start on measured CPU, memory and swap, not load average | Kept | On macOS the load average counts waiting threads |
| Median of 3 readings, latest swap | Kept, and a lower latest reading wins | One odd reading should not start a job |
| Size from past peaks, adaptive margin | Kept, two levels instead of three | Simpler to explain |
| Fewer points for a command that used under 90% of its size | Kept as "clean run" | |
| Priorities with aging, stopping short of the top level | Changed: aging reaches the top | Otherwise urgent work can starve the rest |
| Reserve for the first blocked job | Changed: reserve for every blocked job | Protects each job, not just the first |
| Hard-coded device simulator and container rules | Changed: named resources and `alone` | General |
| Fixed number of places | Changed: optional `max_jobs` | Measured room is the rule |
| A background dispatcher | Changed: any waiter makes the plan | One less process to look after |
| Job files and lock directories | Changed: SQLite and kernel locks | No stale locks, safe on a crash |
| Guessing worker counts from the command line | Dropped: use `--cpu` | Guesses were tied to one test runner |
| Extra free room before resuming after a pause | Dropped | The median already smooths readings |
| Starting and restarting a container engine | Dropped | Not a queue's job |
| Remote hosts | Planned | See the README |

## Choices

- Python 3.11, not 3.10: the standard library reads TOML from 3.11 on.
- No shell: the command is an argument list. Use `sh -c '...'` for a shell.
- One file per concern: `planner` (decide), `learning` (estimate), `crowding`
  (judge a failure), `config`,
  `store` (SQLite), `scheduler` (one shared planning step), `machine` (readings),
  `processes` (find and end), `runner` (wait, run, guard), `tickets` (outlive
  the agent's command), `agents` (the Claude Code hook), `cli`.
