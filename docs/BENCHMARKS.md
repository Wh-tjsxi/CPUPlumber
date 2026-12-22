# Benchmarks

One question: when six AI coding agents each start a 4-process test suite at
the same moment on one laptop, what changes if every suite goes through
`cpuplumber run`?

Short answer, from the run below: **the computer stays responsive and the first
result comes back twice as soon, but all six finish later.** On pure CPU work
CPUPlumber trades total time for responsiveness. It is not a speed-up tool.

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
  4.85 ms on an idle machine, like a keystroke in an editor or a quick `git
  status`. *Slowdown* is its time divided by the idle time: 1.0x means no
  slower than idle.
- **Order:** direct and cpuplumber alternate (D C, C D, D C), and each run waits
  for the machine to calm down (60% idle, at most 20 s) first.

## Results, 22 December 2026

Machine: Apple M1 Pro (8 performance + 2 efficiency cores, 10 in all), 16 GB,
macOS 27.2.1, Python 3.13.2. Other apps were open; CPU was 67–84% idle before
each run. Raw numbers:
[`bench/results/2026-12-22-apple-m1-pro.json`](../bench/results/2026-12-22-apple-m1-pro.json).

n = 3 runs each. Median, with the lowest and highest run in brackets.

| Measure | direct (all at once) | cpuplumber | Better |
| --- | --- | --- | --- |
| Probe slowdown, median | 1.68x (1.56–2.08) | **1.05x** (1.04–1.05) | cpuplumber |
| Probe slowdown, 95th percentile | 3.08x (2.86–3.11) | **1.98x** (1.32–2.36) | cpuplumber |
| Probe slowdown, worst single probe | **3.89x** (3.37–4.20) | 5.59x (3.67–7.78) | direct |
| First job finished, s | 12.6 (12.0–13.2) | **6.2** (5.9–6.2) | cpuplumber |
| Mean job finish time, s | **12.6** (12.2–13.4) | 17.7 (17.5–17.9) | direct |
| All six finished (wall time), s | **12.6** (12.4–13.4) | 29.3 (28.8–29.5) | direct |
| Failed jobs | 0 of 18 | 0 of 18 | same |

## What this means

- **Responsiveness.** With everything at once, 24 busy processes share 10 cores
  and a small interactive task takes 1.68 times as long, at the median. Through
  CPUPlumber it takes 1.05 times as long. The worst single probe was worse
  through CPUPlumber in this run; we have not found out why.
- **Order.** CPUPlumber ran the jobs one after another: one 4-core job leaves
  about 60% of the CPU idle, and the next 4-core job would take it under the
  default 25% idle floor. So the first agent got its result in about 6 s
  instead of about 13 s, and the last one waited.
- **Total time.** Pure CPU work loses little from being shared, so running it
  all at once finished sooner here. Lowering `cpu_idle_floor_pct` or asking for
  fewer cores would let more run together; that was not measured.

## Not measured

- **Memory pressure, swapping and out-of-memory kills.** This is the main thing
  CPUPlumber is built to prevent, and it was not tested: the test machine was
  already using 13.7 GB of swap, and pushing it further would have made it hard
  to use. A test with jobs that allocate real memory, on a machine set aside for
  it, is the next benchmark to add.
- **Real builds and test suites** (cargo, webpack, pytest). The jobs here are
  synthetic CPU loops.
- **Linux.** Only macOS was measured. The test suite runs on Linux and macOS in
  [CI](../.github/workflows/tests.yml), but no timing was taken on Linux.
- **Other settings**, more or fewer jobs, other machines.

## Correctness checks

Speed aside, behaviour is checked by 66 tests (`python3 -m unittest discover -s
tests`, about a minute), run on every push on Ubuntu and macOS with Python 3.11
and 3.13. They cover the planner's invariants in [DESIGN.md](../DESIGN.md):
nothing starts below a floor, named resources are never over-used, `--alone`
jobs never overlap, waiting jobs are not starved, and killed runners leave no
processes behind.
