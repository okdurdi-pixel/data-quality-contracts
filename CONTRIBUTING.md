# Contributing to Contractline

Thanks for looking at the code. This is a small, dependency-free project;
contributions should keep it that way.

## Ground rules

- Python 3.11+ standard library only. No new runtime dependencies.
- Every behaviour change needs a test in `tests/` (`unittest` style).
- Ranking / compatibility / check semantics are documented in
  `docs/DECISIONS.md`; if you change a policy, update the decision record
  or add a new one explaining why.
- Honest labelling: synthetic data and local benchmarks must say so.
  No invented metrics.

## Workflow

```bash
python3 -m unittest discover -s tests -v   # tests
python3 demo.py                            # end-to-end demo
ruff check .                               # lint (config in pyproject.toml)
```

Open an issue first for anything that changes public API or semantics,
so the design discussion happens before the code.
