# Contributing

```sh
PYTHONPATH=src python3 -m unittest discover -s tests
```

Before a pull request, also run `uvx ruff check`, `uvx mypy` and
`python3 bench/soak.py`, which kills agents and jobs at random.

The tests need no packages and take about a minute. They start only tiny jobs,
in temporary folders.

- Change `DESIGN.md` first when a rule changes, then the tests, then the code.
- `planner.py` and `learning.py` do no I/O and read no clock. Keep it that way.
- Standard library only.
- No comments in code. Let names and small functions explain.
- When a test fails, find out which side is wrong. Do not loosen the test.
- A bug fix comes with a test that fails without it.
