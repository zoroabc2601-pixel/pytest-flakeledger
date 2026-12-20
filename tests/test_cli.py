import json

from pytest_flakeledger.cli import main
from pytest_flakeledger.ledger import load_ledger

NODEID = "tests/test_api.py::test_login"


def run(tmp_path, *argv):
    return main(["--ledger", str(tmp_path / "flakeledger.json"), "--today", "2026-12-03", *argv])


def test_add_list_check_remove_flow(tmp_path, capsys):
    assert run(tmp_path, "add", NODEID, "--owner", "zoro", "--reason", "flaky auth", "--issue", "ISSUE-1", "--days", "30") == 0
    ledger = load_ledger(tmp_path / "flakeledger.json")
    assert ledger.entries[0].expires_on.isoformat() == "2027-01-02"

    assert run(tmp_path, "list") == 0
    out = capsys.readouterr().out
    assert NODEID in out and "zoro" in out

    assert run(tmp_path, "check") == 0
    assert "check: ok" in capsys.readouterr().out

    assert run(tmp_path, "remove", NODEID) == 0
    assert load_ledger(tmp_path / "flakeledger.json").entries == []


def test_check_fails_on_expired(tmp_path, capsys):
    assert run(tmp_path, "add", NODEID, "--owner", "zoro", "--reason", "r", "--issue", "I", "--expires", "2026-12-10") == 0
    code = main(["--ledger", str(tmp_path / "flakeledger.json"), "--today", "2026-12-10", "check"])
    assert code == 1
    assert "EXPIRED" in capsys.readouterr().out


def test_check_json_output(tmp_path, capsys):
    run(tmp_path, "add", NODEID, "--owner", "zoro", "--reason", "r", "--issue", "I")
    capsys.readouterr()
    assert run(tmp_path, "check", "--json") == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True
    assert report["active"] == [NODEID]


def test_add_duplicate_errors(tmp_path, capsys):
    run(tmp_path, "add", NODEID, "--owner", "zoro", "--reason", "r", "--issue", "I")
    assert run(tmp_path, "add", NODEID, "--owner", "zoro", "--reason", "r", "--issue", "I") == 2
    assert "already exists" in capsys.readouterr().err


def test_list_empty(tmp_path, capsys):
    assert run(tmp_path, "list") == 0
    assert "empty" in capsys.readouterr().out
