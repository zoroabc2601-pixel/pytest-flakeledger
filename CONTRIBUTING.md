# Contributing

Thanks for helping make flaky-test quarantine honest.

## Setup

```bash
pip install -e . pytest
python -m pytest
```

## Ground rules

- Every behaviour change needs a test. Ledger-format changes need a
  schema discussion first — the format is committed state in other
  people's repos, so breaking it is expensive.
- The ledger core (`ledger.py`) stays standard-library only.
- AI-assisted contributions are welcome under the policy in the
  README: you must be able to explain and defend every line, and the
  tests must pass.

## Good first issues

- Additional report formats for `flakeledger check`.
- Per-entry warning windows ("expires within 7 days") in the summary.
- Support for parametrized nodeid patterns.
