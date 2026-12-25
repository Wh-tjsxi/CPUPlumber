# Notes for coding agents

Two audiences: agents that **use** CPUPlumber in other projects, and agents that
**work on** this repository.

## Using CPUPlumber in another project

Wrap heavy commands, run quick ones directly:

```sh
cpuplumber run -- npm run build
cpuplumber run --cpu 4 -- pytest -n 4
cpuplumber run --time-limit 30m -- cargo test
cpuplumber run --recheck -- npm test
cpuplumber run --ticket -- npm test
```

- The exit code is the command's own (124 time limit, 125 cancelled or queue
  problem, 126/127 cannot run or not found, 137 over `--memory-limit`).
- With `--ticket`, code 75 means the job is not finished. Do not run it again: use
  the `cpuplumber wait` command it shows.
- If it fails, read cpuplumber's last line before you change code. It says whether
  the machine was too crowded for the result to be trusted. `--recheck` runs such a
  failure once more, alone.
- The command may wait before it starts. Run it in the background or with a long
  tool timeout; if your tool kills `cpuplumber` while it waits, the job loses its
  place.
- If it waits, `cpuplumber status` (or `--json`) says why. Do not go around the
  queue.
- It needs write access to `~/.local/state/cpuplumber`.

## Working on this repository

- Tests: `PYTHONPATH=src python3 -m unittest discover -s tests` (about a minute,
  no packages). They must pass before a commit.
- Benchmark: `python3 bench/contention.py --runs 1 --work-s 2` for a quick look;
  see [docs/BENCHMARKS.md](docs/BENCHMARKS.md). Never put a number in the README
  that is not in a committed result file.
- Rules from [CONTRIBUTING.md](CONTRIBUTING.md): change `DESIGN.md` first when a
  rule changes, then tests, then code; `planner.py` and `learning.py` do no I/O
  and read no clock; standard library only; no comments in code.
- `tests/test_config_and_readings.py` parses the first TOML block in `README.md`;
  keep the config example as the first TOML block.
