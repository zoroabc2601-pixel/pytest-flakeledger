import json

import pytest

pytest_plugins = ["pytester"]

LEDGER = {
    "schema_version": 1,
    "entries": [
        {
            "nodeid": "test_sample.py::test_flaky",
            "owner": "zoro",
            "reason": "intermittent failure",
            "issue": "ISSUE-1",
            "quarantined_on": "2026-12-01",
            "expires_on": "2026-12-31",
            "heal_threshold": 2,
        }
    ],
}

FAILING = """
def test_flaky():
    assert False, "boom"

def test_ok():
    assert True
"""

PASSING = """
def test_flaky():
    assert True

def test_ok():
    assert True
"""


@pytest.fixture
def project(pytester):
    pytester.makepyfile(test_sample=FAILING)
    pytester.makefile(".json", flakeledger=json.dumps(LEDGER))
    return pytester


def test_quarantined_failure_does_not_fail_suite(project):
    result = project.runpytest_subprocess("--flakeledger-today=2026-12-03")
    result.assert_outcomes(passed=1, xfailed=1)
    result.stdout.fnmatch_lines(["*quarantined: test_sample.py::test_flaky*"])


def test_expired_entry_fails_session_and_runs_test(project):
    expired = json.loads(json.dumps(LEDGER))
    expired["entries"][0]["expires_on"] = "2026-12-02"
    project.makefile(".json", flakeledger=json.dumps(expired))
    result = project.runpytest_subprocess("--flakeledger-today=2026-12-03")
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["*EXPIRED: test_sample.py::test_flaky*"])


def test_healed_after_consecutive_passes(project):
    project.makepyfile(test_sample=PASSING)
    for _ in range(2):
        result = project.runpytest_subprocess("--flakeledger-today=2026-12-03")
        result.assert_outcomes(passed=1, xpassed=1)
    result.stdout.fnmatch_lines(["*healed: test_sample.py::test_flaky*unquarantine now*"])


def test_update_removes_healed_entry(project):
    project.makepyfile(test_sample=PASSING)
    project.runpytest_subprocess("--flakeledger-today=2026-12-03")
    result = project.runpytest_subprocess(
        "--flakeledger-today=2026-12-03", "--flakeledger-update"
    )
    result.stdout.fnmatch_lines(["*healed: test_sample.py::test_flaky*removed from ledger*"])
    ledger = json.loads((project.path / "flakeledger.json").read_text())
    assert ledger["entries"] == []


def test_failure_resets_streak(project):
    project.makepyfile(test_sample=PASSING)
    project.runpytest_subprocess("--flakeledger-today=2026-12-03")
    project.makepyfile(test_sample=FAILING)
    result = project.runpytest_subprocess("--flakeledger-today=2026-12-03")
    result.stdout.fnmatch_lines(["*pass streak: 0/2*"])
    assert "healed:" not in result.stdout.str()


def test_no_ledger_is_a_noop(pytester):
    pytester.makepyfile(test_sample=PASSING)
    result = pytester.runpytest_subprocess()
    result.assert_outcomes(passed=2)


def test_malformed_ledger_is_usage_error(pytester):
    pytester.makepyfile(test_sample=PASSING)
    pytester.makefile(".json", flakeledger="{bad json")
    result = pytester.runpytest_subprocess()
    assert result.ret != 0
    result.stderr.fnmatch_lines(["*invalid JSON*"])
