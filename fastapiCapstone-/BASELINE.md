# Project Baseline

Baseline captured on 2026-12-01 from commit `bc91326`.

## Verification

- `python3 -m compileall -q app examples tests` completed successfully.
- `python -m pytest -q` passed: 11 tests.
- VS Code reported no diagnostics for the project.

The system Python environment did not include `pytest`, so the test dependencies were installed into a temporary environment outside the repository before running the suite.

No source changes were required.