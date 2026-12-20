import json
from datetime import date

import pytest

from pytest_flakeledger.ledger import (
    Entry,
    History,
    Ledger,
    LedgerError,
    check_report,
    load_history,
    load_ledger,
    save_history,
    save_ledger,
)

TODAY = date(2026, 12, 3)


def make_entry(**overrides):
    base = dict(
        nodeid="tests/test_api.py::test_login",
        owner="zoro",
        reason="intermittent 502 from staging auth",
        issue="https://example.invalid/issues/42",
        quarantined_on=date(2026, 12, 1),
        expires_on=date(2026, 12, 31),
        heal_threshold=3,
    )
    base.update(overrides)
    return Entry(**base)


def test_entry_roundtrip():
    entry = make_entry()
    assert Entry.from_dict(entry.to_dict()) == entry


def test_expiry_is_first_unquarantined_day():
    entry = make_entry(expires_on=date(2026, 12, 31))
    assert not entry.is_expired(date(2026, 12, 30))
    assert entry.is_expired(date(2026, 12, 31))
    assert entry.days_left(date(2026, 12, 30)) == 1


@pytest.mark.parametrize("field", ["nodeid", "owner", "reason", "issue", "quarantined_on", "expires_on"])
def test_missing_required_field_rejected(field):
    raw = make_entry().to_dict()
    del raw[field]
    with pytest.raises(LedgerError, match="missing required field"):
        Entry.from_dict(raw)


def test_empty_owner_rejected():
    raw = make_entry().to_dict()
    raw["owner"] = ""
    with pytest.raises(LedgerError):
        Entry.from_dict(raw)


def test_bad_date_rejected():
    raw = make_entry().to_dict()
    raw["expires_on"] = "31-12-2026"
    with pytest.raises(LedgerError, match="not a valid ISO date"):
        Entry.from_dict(raw)


def test_expiry_before_quarantine_rejected():
    raw = make_entry().to_dict()
    raw["expires_on"] = "2026-11-01"
    with pytest.raises(LedgerError, match="must be after"):
        Entry.from_dict(raw)


@pytest.mark.parametrize("threshold", [0, -1, True, "3"])
def test_bad_heal_threshold_rejected(threshold):
    raw = make_entry().to_dict()
    raw["heal_threshold"] = threshold
    with pytest.raises(LedgerError, match="heal_threshold"):
        Entry.from_dict(raw)


def test_default_heal_threshold_applied():
    raw = make_entry().to_dict()
    del raw["heal_threshold"]
    assert Entry.from_dict(raw).heal_threshold == 5


def test_ledger_add_remove_and_duplicates():
    ledger = Ledger()
    ledger.add(make_entry())
    with pytest.raises(LedgerError, match="already exists"):
        ledger.add(make_entry())
    removed = ledger.remove("tests/test_api.py::test_login")
    assert removed.owner == "zoro"
    with pytest.raises(LedgerError, match="no ledger entry"):
        ledger.remove("tests/test_api.py::test_login")


def test_ledger_rejects_duplicate_nodeids_in_file():
    raw = {"schema_version": 1, "entries": [make_entry().to_dict(), make_entry().to_dict()]}
    with pytest.raises(LedgerError, match="duplicate"):
        Ledger.from_dict(raw)


def test_ledger_rejects_unknown_schema():
    with pytest.raises(LedgerError, match="schema_version"):
        Ledger.from_dict({"schema_version": 99, "entries": []})


def test_active_and_expired_partition():
    ledger = Ledger(
        entries=[
            make_entry(nodeid="a::t1", expires_on=date(2026, 12, 31)),
            make_entry(nodeid="a::t2", expires_on=date(2026, 12, 2)),
        ]
    )
    assert [e.nodeid for e in ledger.active(TODAY)] == ["a::t1"]
    assert [e.nodeid for e in ledger.expired(TODAY)] == ["a::t2"]


def test_save_and_load_ledger(tmp_path):
    path = tmp_path / "flakeledger.json"
    ledger = Ledger(entries=[make_entry()])
    save_ledger(ledger, path)
    assert load_ledger(path) == ledger
    # file is stable, sorted, human-reviewable JSON
    assert json.loads(path.read_text())["entries"][0]["nodeid"] == "tests/test_api.py::test_login"


def test_load_missing_ledger_is_empty(tmp_path):
    assert load_ledger(tmp_path / "nope.json").entries == []


def test_load_invalid_json_raises(tmp_path):
    path = tmp_path / "flakeledger.json"
    path.write_text("{not json")
    with pytest.raises(LedgerError, match="invalid JSON"):
        load_ledger(path)


def test_history_streaks_and_healing():
    history = History()
    assert history.record("a::t1", True) == 1
    assert history.record("a::t1", True) == 2
    assert history.record("a::t1", False) == 0
    assert history.record("a::t1", True) == 1
    ledger = Ledger(entries=[make_entry(nodeid="a::t1", heal_threshold=3)])
    assert history.healed(ledger) == []
    history.record("a::t1", True)
    history.record("a::t1", True)
    assert [e.nodeid for e in history.healed(ledger)] == ["a::t1"]


def test_history_prune_drops_removed_entries():
    history = History(streaks={"a::t1": 2, "gone::t9": 4}, last_outcome={"gone::t9": "passed"})
    history.prune(Ledger(entries=[make_entry(nodeid="a::t1")]))
    assert history.streaks == {"a::t1": 2}
    assert history.last_outcome == {}


def test_history_roundtrip_and_validation(tmp_path):
    path = tmp_path / "history.json"
    history = History(streaks={"a::t1": 2}, last_outcome={"a::t1": "passed"})
    save_history(history, path)
    assert load_history(path) == history
    with pytest.raises(LedgerError, match="streaks"):
        History.from_dict({"schema_version": 1, "streaks": {"a::t1": -1}})


def test_check_report_flags_expired_and_healed():
    ledger = Ledger(
        entries=[
            make_entry(nodeid="a::old", quarantined_on=date(2026, 11, 1),
                       expires_on=date(2026, 12, 1)),
            make_entry(nodeid="a::healed", heal_threshold=2),
            make_entry(nodeid="a::fine"),
        ]
    )
    history = History(streaks={"a::healed": 2, "a::old": 9})
    report = check_report(ledger, history, TODAY)
    assert report["ok"] is False
    assert [i["nodeid"] for i in report["expired"]] == ["a::old"]
    # an expired entry is not also reported healed — expiry wins
    assert [i["nodeid"] for i in report["healed"]] == ["a::healed"]
    assert report["total"] == 3
