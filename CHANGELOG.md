# Changelog

## 0.1.1 — unreleased

Hardening release; no format change (schema_version stays 1).

- `Entry` validates at construction, so the CLI can no longer write a
  ledger it would refuse to load (`add --days -5`,
  `--heal-threshold 0`, blank owner/reason now fail with exit 2 and
  write nothing). Non-string fields in the JSON are rejected instead
  of silently coerced (`123` → `"123"`, `true` → `"True"`).
- Corrupt files always raise `LedgerError`: invalid UTF-8, a directory
  in place of the file, and duplicate JSON keys included. A UTF-8 BOM
  (Windows editors) is accepted.
- Ledger/history saves are atomic (temp file + fsync + `os.replace`):
  a crash or concurrent writer leaves the old or new file, never a
  torn one. The plugin merges history on save, preserving streaks a
  parallel CI shard recorded for other tests.
- Clock skew: an entry whose `quarantined_on` is in the future is
  *pending* — it does not quarantine yet, is named in the plugin
  summary / CLI `list` / `check` (`pending` in `--json`), and cannot
  count as healed.
- A genuinely skipped quarantined test no longer resets its heal
  streak (an XFAIL still does), and reruns within one session count
  once toward a streak.

## 0.1.0 — unreleased

- Initial release: committed quarantine ledger (`flakeledger.json`)
  with mandatory owner, reason, issue, and expiry date per entry.
- Plugin: quarantines listed tests via `xfail(strict=False)`, fails
  the session on expired entries, tracks consecutive-pass streaks,
  reports healed tests, and removes healed entries with
  `--flakeledger-update`.
- CLI: `flakeledger add|list|check|remove`, with `check --json` for
  standalone CI gating.
