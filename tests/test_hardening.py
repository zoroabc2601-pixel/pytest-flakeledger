"""Hardening regressions: corrupted files, concurrent writes, clock skew.

Each test here failed against the 0.1.0 code: the CLI could write a
ledger it then refused to load, corrupt files crashed with raw
UnicodeDecodeError/IsADirectoryError, non-string fields were silently
coerced, a future-dated entry (clock skew) quarantined early, saves
truncated the file in place, and concurrent history writers lost each
other's streaks.
"""

import json
import os
import threading
from datetime import date, datetime

import pytest

from pytest_flakeledger.cli import main
from pytest_flakeledger.ledger import (
    Entry,
    History,
    Ledger,
    LedgerError,
    check_report,
    load_history,
    load_ledger,
    merge_history,
    save_history,
    save_ledger,
)

pytest_plugins = ["pytester"]

TODAY = date(2026, 12, 3)


def make_entry(**overrides):
    base = dict(
        nodeid="tests/test_api.py::test_login",
        owner="zoro",
        reason="intermittent 502",
        issue="ISSUE-42",
        quarantined_on=date(2026, 12, 1),
        expires_on=date(2026, 12, 31),
        heal_threshold=3,
    )
    base.update(overrides)
    return Entry(**base)


# --- Entry validation applies to direct construction (the CLI path) ---

@pytest.mark.parametrize("overrides", [
    {"owner": "   "},
    {"nodeid": ""},
    {"reason": " "},
    {"expires_on": date(2026, 12, 1)},          # not after quarantined_on
    {"expires_on": date(2026, 11, 1)},
    {"heal_threshold": 0},
    {"heal_threshold": -2},
    {"heal_threshold": True},
    {"quarantined_on": datetime(2026, 12, 1, 9, 0)},  # datetime, not date
    {"owner": 42},
])
def test_invalid_entry_rejected_at_construction(overrides):
    with pytest.raises(LedgerError):
        make_entry(**overrides)


def test_cli_add_with_negative_days_writes_nothing(tmp_path):
    path = tmp_path / "flakeledger.json"
    rc = main(["--ledger", str(path), "--today", "2026-12-03", "add",
               "a::t", "--owner", "o", "--reason", "r", "--issue", "i",
               "--days", "-5"])
    assert rc == 2
    assert not path.exists()


def test_cli_add_with_zero_heal_threshold_writes_nothing(tmp_path):
    path = tmp_path / "flakeledger.json"
    rc = main(["--ledger", str(path), "--today", "2026-12-03", "add",
               "a::t", "--owner", "o", "--reason", "r", "--issue", "i",
               "--heal-threshold", "0"])
    assert rc == 2
    assert not path.exists()


# --- Corrupted ledger / history files ---

def test_non_string_fields_rejected_not_coerced():
    raw = make_entry().to_dict()
    raw["nodeid"] = 123
    raw["owner"] = True
    with pytest.raises(LedgerError, match="must be a string"):
        Entry.from_dict(raw)


def test_whitespace_only_field_rejected():
    raw = make_entry().to_dict()
    raw["reason"] = "   "
    with pytest.raises(LedgerError):
        Entry.from_dict(raw)


@pytest.mark.parametrize("data", [b"\xff\xfe{not utf8", b"", b"{", b"[]",
                                  b'{"schema_version": 1}'])
def test_corrupt_ledger_is_ledger_error(tmp_path, data):
    path = tmp_path / "flakeledger.json"
    path.write_bytes(data)
    with pytest.raises(LedgerError):
        load_ledger(path)


def test_ledger_path_is_directory_is_ledger_error(tmp_path):
    with pytest.raises(LedgerError):
        load_ledger(tmp_path)


def test_utf8_bom_ledger_loads(tmp_path):
    path = tmp_path / "flakeledger.json"
    payload = json.dumps({"schema_version": 1, "entries": []})
    path.write_bytes(b"\xef\xbb\xbf" + payload.encode("utf-8"))
    assert load_ledger(path).entries == []


def test_duplicate_json_keys_rejected(tmp_path):
    path = tmp_path / "flakeledger.json"
    path.write_text('{"schema_version": 1, "schema_version": 1, "entries": []}')
    with pytest.raises(LedgerError, match="duplicate"):
        load_ledger(path)


def test_corrupt_history_is_ledger_error(tmp_path):
    path = tmp_path / "history.json"
    path.write_bytes(b"\xff\xfe")
    with pytest.raises(LedgerError):
        load_history(path)


# --- Atomic, concurrency-safe saves ---

def test_failed_save_leaves_original_intact(tmp_path, monkeypatch):
    path = tmp_path / "flakeledger.json"
    save_ledger(Ledger(entries=[make_entry()]), path)
    original = path.read_text()

    def boom(*args, **kwargs):
        raise OSError("simulated crash during replace")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        save_ledger(Ledger(entries=[]), path)
    assert path.read_text() == original
    # no temp-file litter left behind
    assert [p.name for p in tmp_path.iterdir()] == ["flakeledger.json"]


def test_concurrent_saves_always_leave_valid_json(tmp_path):
    path = tmp_path / "history.json"
    save_history(History(streaks={"a::t": 0}), path)

    def writer(n):
        for i in range(30):
            save_history(History(streaks={f"w{n}::t": i}), path)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    history = load_history(path)  # must parse: never a torn write
    assert len(history.streaks) == 1


def test_merge_history_preserves_other_writers_streaks():
    # This run recorded a::t; another shard recorded b::t meanwhile.
    existing = History(streaks={"a::t": 1, "b::t": 4},
                       last_outcome={"a::t": "passed", "b::t": "passed"})
    current = History(streaks={"a::t": 2}, last_outcome={"a::t": "passed"})
    merged = merge_history(existing, current, recorded={"a::t"})
    assert merged.streaks == {"a::t": 2, "b::t": 4}
    assert merged.last_outcome == {"a::t": "passed", "b::t": "passed"}


# --- Clock skew: quarantined_on in the future ---

def test_future_entry_is_pending_not_active():
    entry = make_entry(quarantined_on=date(2027, 1, 1),
                       expires_on=date(2027, 2, 1))
    ledger = Ledger(entries=[entry])
    assert ledger.active(TODAY) == []
    assert ledger.pending(TODAY) == [entry]
    assert ledger.expired(TODAY) == []
    report = check_report(ledger, History(), TODAY)
    assert report["active"] == []
    assert report["pending"] == [entry.nodeid]
    assert report["ok"] is True


def test_entry_active_on_quarantine_day():
    entry = make_entry(quarantined_on=TODAY)
    assert Ledger(entries=[entry]).active(TODAY) == [entry]


# --- Plugin behaviour ---

LEDGER = {
    "schema_version": 1,
    "entries": [{
        "nodeid": "test_sample.py::test_flaky",
        "owner": "zoro", "reason": "intermittent", "issue": "ISSUE-1",
        "quarantined_on": "2026-12-01", "expires_on": "2026-12-31",
        "heal_threshold": 2,
    }],
}
PASSING = "def test_flaky():\n    assert True\n"
SKIPPING = ("import pytest\n\n"
            "@pytest.mark.skip(reason='env down')\n"
            "def test_flaky():\n    assert True\n")


def test_skipped_quarantined_test_does_not_reset_streak(pytester):
    pytester.makepyfile(test_sample=PASSING)
    pytester.makefile(".json", flakeledger=json.dumps(LEDGER))
    pytester.runpytest_subprocess("--flakeledger-today=2026-12-03")
    pytester.makepyfile(test_sample=SKIPPING)
    result = pytester.runpytest_subprocess("--flakeledger-today=2026-12-03")
    result.stdout.fnmatch_lines(["*pass streak: 1/2*"])
    pytester.makepyfile(test_sample=PASSING)
    result = pytester.runpytest_subprocess("--flakeledger-today=2026-12-03")
    result.stdout.fnmatch_lines(["*healed: test_sample.py::test_flaky*"])


def test_future_entry_does_not_quarantine(pytester):
    ledger = json.loads(json.dumps(LEDGER))
    ledger["entries"][0]["quarantined_on"] = "2026-12-10"
    pytester.makepyfile(test_sample="def test_flaky():\n    assert False\n")
    pytester.makefile(".json", flakeledger=json.dumps(ledger))
    result = pytester.runpytest_subprocess("--flakeledger-today=2026-12-03")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*not yet active*"])
