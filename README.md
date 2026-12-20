# pytest-flakeledger

Flaky-test quarantine that cannot be forgotten.

Most teams quarantine a flaky test with `@pytest.mark.xfail` or a skip
list — and then nobody remembers why, who owns the fix, or when the
quarantine was supposed to end. pytest-flakeledger manages quarantine
as a **committed ledger file** where every entry must carry an owner, a
reason, an issue link, and an **expiry date**:

- **CI fails when an entry expires.** The test runs unquarantined again
  and the session exits non-zero naming the expired entry, its owner,
  and its issue. Renew it deliberately or fix the flake — silence is
  not an option.
- **Healed tests are detected.** A quarantined test that passes K
  consecutive runs (default 5, per-entry configurable) is reported as
  `healed: unquarantine now`. With `--flakeledger-update` the entry is
  removed from the ledger automatically.
- **The ledger is reviewable state.** `flakeledger.json` lives in your
  repo; adding or renewing a quarantine is a diff your team reviews,
  with the expiry visible in every PR.

## Install

```bash
pip install pytest-flakeledger
```

## Quickstart

Quarantine a test:

```bash
flakeledger add tests/test_api.py::test_login \
  --owner alice \
  --reason "intermittent 502 from staging auth" \
  --issue https://github.com/you/repo/issues/42 \
  --days 30
```

This writes (or updates) `flakeledger.json`:

```json
{
  "schema_version": 1,
  "entries": [
    {
      "nodeid": "tests/test_api.py::test_login",
      "owner": "alice",
      "reason": "intermittent 502 from staging auth",
      "issue": "https://github.com/you/repo/issues/42",
      "quarantined_on": "2026-12-03",
      "expires_on": "2027-01-02",
      "heal_threshold": 5
    }
  ]
}
```

Run pytest as usual. The quarantined test is marked
`xfail(strict=False)` — a failure no longer fails your suite, a pass
shows as XPASS and feeds the heal streak. Every run ends with a
summary:

```
flakeledger summary
-------------------
  quarantined: tests/test_api.py::test_login (owner: alice, expires: 2027-01-02, 30d left, this run: failed, pass streak: 0/5)
```

When the streak reaches the threshold:

```
  healed: tests/test_api.py::test_login passed 5+ consecutive runs — unquarantine now (or rerun with --flakeledger-update)
```

When an entry expires:

```
  EXPIRED: tests/test_api.py::test_login quarantine expired on 2027-01-02 (owner: alice, issue: ...) — fix the flake or renew the entry; the test ran unquarantined and this session is failed
```

## CLI

```bash
flakeledger add <nodeid> --owner NAME --reason TEXT --issue URL [--expires YYYY-MM-DD | --days N] [--heal-threshold K]
flakeledger list
flakeledger check [--json]     # exit 1 if any entry is expired — usable as a standalone CI gate
flakeledger remove <nodeid>
```

Global options: `--ledger PATH` (default `flakeledger.json`),
`--history PATH`, `--today YYYY-MM-DD` (testing).

## Plugin options

| Option | Meaning |
|---|---|
| `--flakeledger PATH` | ledger file (default `flakeledger.json`) |
| `--flakeledger-history PATH` | run-history file (default `.flakeledger-history.json` next to the ledger) |
| `--flakeledger-no-history` | disable streak tracking and healed detection |
| `--flakeledger-update` | remove healed entries from the ledger at session end |
| `--flakeledger-today YYYY-MM-DD` | override today for expiry checks (testing) |

## How streaks work

Pass/fail outcomes for quarantined tests are recorded in the history
file (`.flakeledger-history.json`). A pass increments the streak, a
failure resets it to zero. In CI, cache or persist that file between
runs if you want healed detection across runs; without persistence,
streaks simply restart — expiry enforcement works regardless, because
it depends only on the committed ledger and the date.

Commit the ledger; do not commit the history file (it is per-machine
run state). Add `.flakeledger-history.json` to your `.gitignore`.

Ledger and history writes are atomic (temp file + rename), so a crash
or a parallel CI shard sharing the history file cannot leave a torn
file; the plugin also merges on save, preserving streaks other shards
recorded for tests this run did not touch. (Two shards recording the
*same* test concurrently still resolve last-writer-wins for that test.)
An entry whose `quarantined_on` is in the future — usually clock skew —
is *pending*: it does not quarantine yet and is called out in the
summary instead of silently applying early. A skipped quarantined test
neither extends nor resets its streak.

## Ledger format rules

- `schema_version` must be `1`.
- Every entry requires `nodeid`, `owner`, `reason`, `issue`,
  `quarantined_on`, and `expires_on`. Missing or empty fields are
  rejected — an entry without an owner or expiry is exactly the
  failure mode this tool exists to prevent.
- `expires_on` must be after `quarantined_on`, and is the **first day
  the quarantine no longer applies**.
- `heal_threshold` is a positive integer (default 5).
- Duplicate nodeids are rejected.

## Development

```bash
pip install -e . pytest
python -m pytest
```

**AI-use policy:** this project is developed with AI assistance. Every
change is human-reviewed line by line, and the test suite — not the
model — is the arbiter of correctness. The same standard applies to
contributions: AI-assisted PRs are welcome when the author can explain
and defend the code and the tests pass.

## License

MIT
