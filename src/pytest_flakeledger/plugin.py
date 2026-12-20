"""pytest plugin hooks for pytest-flakeledger.

Behaviour:
- Tests listed in the ledger (and not expired) are quarantined: marked
  ``xfail(strict=False)`` so a failure does not fail the suite, while a
  pass still shows up as XPASS and feeds the heal streak.
- Expired entries no longer quarantine their test, and the session
  exits non-zero with the expired entries named — quarantine debt must
  be renewed or fixed, never silently kept.
- Quarantined tests that pass ``heal_threshold`` consecutive runs are
  reported as healed ("unquarantine now"). With ``--flakeledger-update``
  healed entries are removed from the ledger file at session end.
- Run streaks persist in a history JSON file next to the ledger
  (``.flakeledger-history.json`` by default); disable with
  ``--flakeledger-no-history``.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from pytest_flakeledger.ledger import (
    Entry,
    History,
    Ledger,
    LedgerError,
    load_history,
    load_ledger,
    merge_history,
    save_history,
    save_ledger,
)

DEFAULT_LEDGER = "flakeledger.json"
DEFAULT_HISTORY = ".flakeledger-history.json"


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("flakeledger", "flaky-test quarantine ledger")
    group.addoption(
        "--flakeledger",
        action="store",
        default=DEFAULT_LEDGER,
        metavar="PATH",
        help=f"path to the quarantine ledger JSON (default: {DEFAULT_LEDGER})",
    )
    group.addoption(
        "--flakeledger-history",
        action="store",
        default=None,
        metavar="PATH",
        help=f"path to the run-history JSON (default: {DEFAULT_HISTORY} next to the ledger)",
    )
    group.addoption(
        "--flakeledger-no-history",
        action="store_true",
        default=False,
        help="do not read or write run history (healed detection disabled)",
    )
    group.addoption(
        "--flakeledger-update",
        action="store_true",
        default=False,
        help="remove healed entries from the ledger file at session end",
    )
    group.addoption(
        "--flakeledger-today",
        action="store",
        default=None,
        metavar="YYYY-MM-DD",
        help="override 'today' for expiry checks (mainly for testing)",
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "flakeledger: test is quarantined via the flakeledger ledger"
    )
    today_raw = config.getoption("--flakeledger-today")
    try:
        today = date.fromisoformat(today_raw) if today_raw else date.today()
    except ValueError:
        raise pytest.UsageError(f"--flakeledger-today {today_raw!r} is not an ISO date") from None
    ledger_path = Path(config.getoption("--flakeledger"))
    try:
        ledger = load_ledger(ledger_path)
    except LedgerError as exc:
        raise pytest.UsageError(str(exc)) from exc
    history_path: Path | None = None
    history = History()
    if not config.getoption("--flakeledger-no-history"):
        history_path = (
            Path(config.getoption("--flakeledger-history"))
            if config.getoption("--flakeledger-history")
            else ledger_path.parent / DEFAULT_HISTORY
        )
        try:
            history = load_history(history_path)
        except LedgerError as exc:
            raise pytest.UsageError(str(exc)) from exc
    state = _State(
        ledger=ledger,
        ledger_path=ledger_path,
        history=history,
        history_path=history_path,
        today=today,
        update=config.getoption("--flakeledger-update"),
    )
    config._flakeledger = state  # type: ignore[attr-defined]


class _State:
    def __init__(
        self,
        *,
        ledger: Ledger,
        ledger_path: Path,
        history: History,
        history_path: Path | None,
        today: date,
        update: bool,
    ) -> None:
        self.ledger = ledger
        self.ledger_path = ledger_path
        self.history = history
        self.history_path = history_path
        self.today = today
        self.update = update
        self.quarantined: dict[str, Entry] = {}
        self.expired: list[Entry] = ledger.expired(today)
        self.pending: list[Entry] = ledger.pending(today)
        self.outcomes: dict[str, bool] = {}
        self.removed_healed: list[Entry] = []

    @property
    def healed(self) -> list[Entry]:
        expired_ids = {e.nodeid for e in self.expired}
        return [e for e in self.history.healed(self.ledger)
                if e.nodeid not in expired_ids and not e.is_pending(self.today)]


def _state(config: pytest.Config) -> _State:
    return config._flakeledger  # type: ignore[attr-defined,no-any-return]


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    state = _state(config)
    if not state.ledger.entries:
        return
    active = {e.nodeid: e for e in state.ledger.active(state.today)}
    for item in items:
        entry = active.get(item.nodeid)
        if entry is None:
            continue
        state.quarantined[item.nodeid] = entry
        item.add_marker(
            pytest.mark.xfail(
                reason=(
                    f"flakeledger quarantine until {entry.expires_on.isoformat()} "
                    f"(owner: {entry.owner}, issue: {entry.issue})"
                ),
                strict=False,
            )
        )
        item.add_marker(pytest.mark.flakeledger)


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    # Outcomes are recorded in pytest_runtest_makereport's wrapper below,
    # where the config is reachable; this hook only exists so other
    # plugins see the standard flow. Kept intentionally empty.
    return None


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo):  # type: ignore[no-untyped-def]
    report = yield
    state = _state(item.config)
    if report.when != "call" or item.nodeid not in state.quarantined:
        return report
    if report.outcome == "skipped" and not getattr(report, "wasxfail", None):
        # A genuinely skipped test neither passed nor failed; it must
        # not reset (or extend) the heal streak. (An XFAIL also reports
        # outcome "skipped", but carries wasxfail — that is a failure.)
        return report
    if item.nodeid in state.outcomes:
        # Rerun/retry within one session counts once: a streak is
        # consecutive *runs*, not attempts.
        return report
    # A quarantined test "passes" when the underlying call passed, which
    # pytest reports as XPASS (outcome "passed" with wasxfail set) or a
    # plain pass if the xfail marker did not apply. A failure is XFAIL.
    passed = report.outcome == "passed"
    state.outcomes[item.nodeid] = passed
    state.history.record(item.nodeid, passed)
    return report


def _save_history_merged(state: _State) -> None:
    """Persist history without clobbering a concurrent writer's streaks
    for nodeids this run did not record (parallel CI shards)."""
    if state.history_path is None:
        return
    try:
        existing = load_history(state.history_path)
    except LedgerError:
        existing = History()
    merged = merge_history(existing, state.history, set(state.outcomes))
    merged.prune(state.ledger)
    state.history = merged
    save_history(merged, state.history_path)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    state = _state(session.config)
    if state.history_path is not None and state.outcomes:
        _save_history_merged(state)
    healed = state.healed
    if state.update and healed:
        state.removed_healed = list(healed)
        for entry in healed:
            state.ledger.remove(entry.nodeid)
        save_ledger(state.ledger, state.ledger_path)
        if state.history_path is not None:
            _save_history_merged(state)
    if state.expired and exitstatus == 0:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter, exitstatus: int, config: pytest.Config
) -> None:
    state = _state(config)
    if not state.ledger.entries and not state.expired and not state.removed_healed:
        return
    write = terminalreporter.write_line
    write("")
    write("flakeledger summary")
    write("-------------------")
    for nodeid, entry in sorted(state.quarantined.items()):
        streak = state.history.streak(nodeid)
        outcome = state.outcomes.get(nodeid)
        outcome_text = {True: "passed", False: "failed"}.get(outcome, "not run")
        write(
            f"  quarantined: {nodeid} (owner: {entry.owner}, "
            f"expires: {entry.expires_on.isoformat()}, {entry.days_left(state.today)}d left, "
            f"this run: {outcome_text}, pass streak: {streak}/{entry.heal_threshold})"
        )
    healed_now = state.removed_healed or state.healed
    for entry in healed_now:
        verb = "removed from ledger" if state.update else "unquarantine now (or rerun with --flakeledger-update)"
        write(
            f"  healed: {entry.nodeid} passed {entry.heal_threshold}+ "
            f"consecutive runs — {verb}"
        )
    for entry in state.expired:
        write(
            f"  EXPIRED: {entry.nodeid} quarantine expired on {entry.expires_on.isoformat()} "
            f"(owner: {entry.owner}, issue: {entry.issue}) — fix the flake or renew the entry; "
            f"the test ran unquarantined and this session is failed"
        )
    for entry in state.pending:
        write(
            f"  not yet active: {entry.nodeid} quarantine starts "
            f"{entry.quarantined_on.isoformat()} (future date — clock skew?); "
            f"the test ran unquarantined"
        )
    unrun = [e.nodeid for e in state.ledger.active(state.today) if e.nodeid not in state.quarantined]
    for nodeid in sorted(unrun):
        write(f"  not collected this run: {nodeid}")
