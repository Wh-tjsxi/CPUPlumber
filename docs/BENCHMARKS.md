# Benchmarks

One question: when six AI coding agents each start a 4-process test suite at
the same moment on one laptop, what changes if every suite goes through
`cpuplumber run`?

Short answer, from the runs below: **the first result comes back about twice as soon, but
all six finish later.** CPUPlumber is not a speed-up tool.

## Rerun it

```sh
git clone https://github.com/Wh-tjsxi/CPUPlumber && cd CPUPlumber
python3 bench/contention.py                       # 3 runs of each way, about 2–3 minutes
python3 bench/contention.py --runs 1 --work-s 2   # a quick look, under 30 seconds
```

Standard library only, no install needed. It uses a temporary state folder and
no config file, so it never touches your own queue. Ctrl-C ends every process it
started. Add `--out results.json` to keep the raw numbers.

## What it does

[`bench/contention.py`](../bench/contention.py):

- **Jobs:** 6 jobs start at the same moment. Each starts 4 worker processes,
  and each worker does 4 seconds of pure-Python CPU work (timed on this machine
  at rest). That is 96 core-seconds of work on a 10-core machine.
- **direct:** every job starts at once, as when agents run `pytest -n 4` side by
  side.
- **cpuplumber:** every job is `cpuplumber run --cpu 4 --memory 300M -- <job>`,
  with default settings and an empty state folder.
- **Probe:** every 0.2 s the benchmark does a small fixed task that takes
  about 4.8 ms at its fastest. *Slowdown* is its time divided by the fastest of 20
  probes run back to back before the test. That is full speed, not the speed on an
  idle Mac, which is slower (see the results).
- **Order:** direct and cpuplumber alternate (D C, C D, D C), and each run waits
  for the machine to calm down (60% idle, at most 20 s) first.

## Results, 25 December 2026

The current code, where queued jobs count for half their cores. Same machine and method as
below; CPU was 78–85% idle before each run. n = 3 runs each. Median, with the lowest and
highest run in brackets. Raw numbers:
[`2026-12-25-apple-m1-pro.json`](../bench/results/2026-12-25-apple-m1-pro.json).

| Measure | direct (all at once) | cpuplumber | Better |
| --- | --- | --- | --- |
| First job finished, s | 11.5 (11.5–11.6) | **6.1** (5.5–6.2) | cpuplumber |
| Mean job finish time, s | 11.6 (11.6–11.6) | **10.7** (10.1–10.7) | cpuplumber |
| All six finished (wall time), s | **11.7** (11.6–11.7) | 15.3 (14.8–15.5) | direct |
| Probe slowdown, median | **1.86x** (1.84–2.04) | 2.48x (1.83–2.48) | direct |
| Failed jobs | 0 of 18 | 0 of 18 | same |

**What the newer CPU rule costs:** in 0.3.0 all six needed 28.9 s, but a small task took 1.04
times its fastest time. Now two jobs run together, all six need 15.3 s, and that advantage is
gone. `max_jobs = 1` runs one job at a time, small ones too. The probe is an imperfect
measure: it is slow on an idle Mac too, as described below.

## Results of 0.3.0, 24 December 2026

Machine: Apple M1 Pro (8 performance + 2 efficiency cores, 10 in all), 16 GB,
macOS 27.2.1, Python 3.13.2. Other apps were open; CPU was 74–84% idle before
each run. Raw numbers:
[`2026-12-24-apple-m1-pro.json`](../bench/results/2026-12-24-apple-m1-pro.json), and
the [run of 22 December](../bench/results/2026-12-22-apple-m1-pro.json) with older code.

n = 3 runs each. Median, with the lowest and highest run in brackets.

| Measure | direct (all at once) | cpuplumber | Better |
| --- | --- | --- | --- |
| Probe slowdown, median | 1.63x (1.58–2.06) | **1.04x** (1.04–1.09) | cpuplumber |
| Probe slowdown, 95th percentile | 2.79x (2.67–3.69) | 3.69x (3.39–4.48) | not a fair measure |
| Probe slowdown, worst single probe | 3.70x (3.62–4.84) | 5.44x (5.00–5.65) | not a fair measure |
| First job finished, s | 12.2 (12.1–12.2) | **6.0** (6.0–6.2) | cpuplumber |
| Mean job finish time, s | **12.3** (12.2–12.4) | 17.5 (17.5–17.5) | direct |
| All six finished (wall time), s | **12.4** (12.3–12.4) | 28.9 (28.9–29.0) | direct |
| Failed jobs | 0 of 18 | 0 of 18 | same |

**The slow probes do not measure crowding.** The probe is compared with its fastest
time, and on an idle Mac with no jobs at all it took 4.8 to 4.9 times that at the
median ([check](../bench/results/2026-12-24-probe-check.txt)). We suspect power
saving, but did not verify it. An earlier version of this page counted the 95th
percentile as a win for CPUPlumber. That was wrong.

### What this meant

- **Speed of a small task.** With everything at once, 24 busy processes share 10
  cores and the probe takes 1.63 times its fastest time, at the median. Through
  CPUPlumber it takes 1.04 times. How the computer feels to use was not measured.
- **Order.** CPUPlumber ran the jobs one after another: one 4-core job leaves
  about 60% of the CPU idle, and the next 4-core job would take it under the
  default 25% idle floor. So the first agent got its result in about 6 s
  instead of about 13 s, and the last one waited.
- **Total time.** Pure CPU work loses little from being shared, so running it
  all at once finished sooner here. Asking for fewer cores should let more
  run together; that was not measured.

## A real test suite beside heavy jobs, 24 December 2026

[`bench/false_failures.py`](../bench/false_failures.py) starts Vue's `unit` tests
(commit `cb2be66`, 3,881 tests that pass, Node 24.24.0, 4 workers) next to heavy
jobs, and compares ways to start them. Same machine as above. n = 3 runs each;
median seconds until everything had finished.

| Heavy jobs | All at once | Limit of 2 | Limit of 4 | CPUPlumber | Robosled 1.0.4 |
| --- | --- | --- | --- | --- | --- |
| 14 jobs of 1 core | **14.2** | 35.0 | 18.6 | 29.1 | 24.5 |
| 6 jobs of 4 cores | 18.7 | 18.9 | **17.2** | 38.1 | 20.1 |
| 4 jobs of 8 cores | 24.0 | **22.3** | 22.5 | 31.3 | 24.6 |
| Vue runs with a false failure | 1 of 9 | 0 of 9 | 0 of 9 | 0 of 9 | 0 of 9 |

- **CPUPlumber was slower than a plain limit of 4 in every row.** The 25% idle floor
  is not the main reason. With `cpu_idle_floor_pct = 5` (n = 2 each) the small jobs
  finished in 25.4 s instead of 31.3 s, but medium (38.8 s against 38.5 s) and large
  jobs (30.9 s against 31.1 s) did not change.
- **False failures were too rare here to rank the tools.** The one failure was a
  test that expects work to take under 30 ms.
- A limit of 2 was among the fastest for big jobs and the slowest for small ones.
  A limit of 4 did well in all three.
- Robosled was given the same 1 GB per job as CPUPlumber. It gates memory, not
  CPU, and these jobs use little memory, so this is not the case it is built for.

Raw numbers: `bench/results/2026-12-24-false-failures-*.json` and
`bench/results/2026-12-24-idle-floor-*.json`.

```sh
python3 bench/false_failures.py --folder PROJECT --heavy 6 --workers 4 -- TEST COMMAND
```

### The same with the newer CPU rule, 25 December 2026

Queued jobs now count for half their cores. Old and new code took turns, n = 3 each;
median seconds until everything had finished.

| Heavy jobs | CPUPlumber before | CPUPlumber now | Limit of 4 |
| --- | --- | --- | --- |
| 14 jobs of 1 core | 29.0 | 26.4 | **18.1** |
| 6 jobs of 4 cores | 38.0 | 20.5 | **19.3** |
| 4 jobs of 8 cores | 29.1 | 23.9 | **21.9** |
| Vue runs with a false failure | 0 of 9 | 1 of 9 | 1 of 9 |

- **Faster in total, still behind a plain limit of 4.** Small jobs wait for memory
  here, not CPU: each reserved 1 GB.
- **Vue's own answer came later** in every row: 26.4, 20.4 and 17.2 s, before 15.4,
  20.2 and 15.1 s.
- **More runs together, so a test with a time limit can fail again.** All runs here were
  without `--recheck`, which is made for that.

Raw numbers: [`2026-12-25-cpu-sharing-vue.json`](../bench/results/2026-12-25-cpu-sharing-vue.json).

### Python, Rust and Go, 25 December 2026

The same benchmark with 6 jobs of 4 cores, n = 3 each. Median seconds until everything
had finished, and false failures.

| Test suite | All at once | Limit of 2 | CPUPlumber | With `--recheck` |
| --- | --- | --- | --- | --- |
| [anyio](https://github.com/agronholm/anyio), Python, 1,007 tests | **29.2**, 0 of 3 | 30.4, 0 of 3 | 29.8, 0 of 3 | 30.4, 0 of 3 |
| [crossbeam-channel](https://github.com/crossbeam-rs/crossbeam), Rust, 127 tests | **12.9**, 0 of 3 | 19.8, 0 of 3 | 16.5, 0 of 3 | 20.9, 0 of 3 |

- **CPUPlumber brought no benefit here.** Both suites pass on a crowded machine, and
  starting everything at once was fastest.
- **Go gave no answer.** Part of [raft](https://github.com/hashicorp/raft)'s tests
  failed in 3 of 12 runs with nothing beside them, so its 5 failures in the 12 runs of the
  comparison cannot be blamed on any way of starting.
- Only a part of each suite ran, to take 10 to 35 s. anyio's socket tests were left out,
  because they need a shorter folder path than the test had. Of raft only the `TestRaft_`
  tests ran, without two slow ones and one that had failed at rest.

Raw numbers: `bench/results/2026-12-25-real-*.json`.

## Real Claude Code agents, 25 December 2026

[`bench/agents.py`](../bench/agents.py) starts 4 real Claude Code agents at once. Each
gets its own copy of a small project with one bug. Its tests need 4 processes for
about 8 s and have a time limit of 1.4 times that. Claude Code 2.1.358, model `sonnet`,
Apple M1 Pro, two rounds.

| 8 agents each | No queue | CPUPlumber hook |
| --- | --- | --- |
| Saw a false "too slow" failure | 8 | **0** |
| Rewrote correct code because of it | 6 | **0** |
| Fixed the real bug | 8 | 8 |
| Said "not finished yet", and the agent then waited | | 11 of 11 |
| Seconds for each agent, median (range) | **27** (26–44) | 67 (62–71) |

- **The first try failed.** All four agents began with a line like `ls -la; python3 -m
  unittest`. The hook of 0.3.0 did not see the test in it, and all four got the false
  failure. The table shows the hook after that was fixed; the 4 earlier agents are in the raw data.
- **The new CPU rule let the first runs overlap.** `--recheck` noticed and ran them again, alone.
  That is part of the longer time.
- **What this does not show:** the project was made for this test, with a tight time limit and
  agents that start at the same moment. How often it happens in daily work was not
  measured. A ticket waited 20 s here instead of 9 minutes, to see what agents do then.

Raw data, with every command the agents ran:
[`2026-12-25-claude-code-agents.json`](../bench/results/2026-12-25-claude-code-agents.json).

## When memory really runs out, 25 December 2026

[`bench/memory.py`](../bench/memory.py) starts 6 jobs that each fill 28% of the memory,
26 GB together, on a GitHub Linux machine with 16 GB, 3 GB of swap and 4 cores.

| Way | Jobs that finished | Lowest free memory | Runs |
| --- | --- | --- | --- |
| At once, in a box of 14 GB and 2 GB swap | 3 of 6, the kernel killed 3 | 5% | 1 |
| CPUPlumber, true sizes | **6 of 6** | 34% | 2 |
| CPUPlumber, a tenth of the true size, `--restartable` | **6 of 6**, 3 stopped and run again | 0.5 to 0.8% | 2 |

- **Why a box:** at once and without one, GitHub's whole job ended both times. The log
  does not say why, so it is not counted.
- **The third row is close to the edge.** Free memory fell under 1% before CPUPlumber
  stopped a job. It is a safety net, not a plan: give `--memory` when you know it.
- The jobs only fill memory. Real builds were not measured.

This runs in [CI](../.github/workflows/tests.yml) on every pull request. Raw numbers:
[`2026-12-25-linux-memory.json`](../bench/results/2026-12-25-linux-memory.json).

## Is the verdict right?

[`bench/verdicts.py`](../bench/verdicts.py) runs small checks whose right answer is
known through `cpuplumber run --recheck`. n = 5 each, same machine.

| Case | Right | Run twice |
| --- | --- | --- |
| Good check, calm machine | 5 of 5 | 0 |
| Good check with a time limit, crowded machine | 5 of 5 | 5 |
| Broken check, calm machine | 5 of 5 | 0 |
| Broken check, crowded machine | 5 of 5 | 5 |
| Broken check that fills the CPU by itself | 5 of 5 | 0 |

These cases are clear-cut: the crowd was 30 busy processes on 10 cores. Half-crowded
machines, where the verdict is harder, were not measured. Raw data:
[`2026-12-24-verdicts.json`](../bench/results/2026-12-24-verdicts.json).

## Not measured

- **Memory running out on a Mac.** It was measured on Linux only.
- **Real builds.** The heavy jobs here are synthetic loops that use CPU or memory.
- **Agents other than Claude Code**, and agents on large projects.
- **Speed on Linux.** All timings are from macOS.
- **Other settings**, more or fewer jobs, other machines.

## Correctness checks

Speed aside, behaviour is checked by 142 tests (`python3 -m unittest discover -s
tests`, about two minutes), run on every push on Ubuntu and macOS with Python 3.11
and 3.13. They cover the planner's invariants in [DESIGN.md](../DESIGN.md):
nothing starts below a floor, named resources are never over-used, `--alone`
jobs never overlap, waiting jobs are not starved, and killed runners leave no
processes behind.
