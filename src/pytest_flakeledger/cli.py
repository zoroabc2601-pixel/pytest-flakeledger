"""Command-line interface: ``flakeledger add|list|check|remove``."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

from pytest_flakeledger.ledger import (
    DEFAULT_HEAL_THRESHOLD,
    Entry,
    LedgerError,
    check_report,
    load_history,
    load_ledger,
    save_ledger,
)

DEFAULT_LEDGER = "flakeledger.json"
DEFAULT_HISTORY = ".flakeledger-history.json"


def _today(args: argparse.Namespace) -> date:
    return date.fromisoformat(args.today) if args.today else date.today()


def _cmd_add(args: argparse.Namespace) -> int:
    ledger = load_ledger(args.ledger)
    today = _today(args)
    expires = date.fromisoformat(args.expires) if args.expires else today + timedelta(days=args.days)
    entry = Entry(
        nodeid=args.nodeid,
        owner=args.owner,
        reason=args.reason,
        issue=args.issue,
        quarantined_on=today,
        expires_on=expires,
        heal_threshold=args.heal_threshold,
    )
    ledger.add(entry)
    save_ledger(ledger, args.ledger)
    print(f"quarantined {entry.nodeid} until {entry.expires_on.isoformat()} (owner: {entry.owner})")
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    ledger = load_ledger(args.ledger)
    today = _today(args)
    history = load_history(args.history or Path(args.ledger).parent / DEFAULT_HISTORY)
    if not ledger.entries:
        print("ledger is empty")
        return 0
    for entry in sorted(ledger.entries, key=lambda e: e.nodeid):
        if entry.is_expired(today):
            status = "EXPIRED"
        elif entry.is_pending(today):
            status = f"not yet active (starts {entry.quarantined_on.isoformat()})"
        else:
            status = f"{entry.days_left(today)}d left"
        streak = history.streak(entry.nodeid)
        healed = (" HEALED" if streak >= entry.heal_threshold
                  and not entry.is_expired(today) and not entry.is_pending(today)
                  else "")
        print(
            f"{entry.nodeid}\n"
            f"  owner: {entry.owner}  issue: {entry.issue}  expires: {entry.expires_on.isoformat()} ({status}){healed}\n"
            f"  reason: {entry.reason}\n"
            f"  pass streak: {streak}/{entry.heal_threshold}"
        )
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    ledger = load_ledger(args.ledger)
    history = load_history(args.history or Path(args.ledger).parent / DEFAULT_HISTORY)
    report = check_report(ledger, history, _today(args))
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"ledger: {report['total']} entries, {len(report['active'])} active")
        for item in report["expired"]:
            print(f"EXPIRED {item['nodeid']} (owner: {item['owner']}, expired {item['expires_on']})")
        for nodeid in report["pending"]:
            print(f"PENDING {nodeid} (quarantine starts in the future — clock skew?)")
        for item in report["healed"]:
            print(f"HEALED {item['nodeid']} (streak {item['streak']}/{item['heal_threshold']}) — unquarantine now")
        print("check: FAILED" if not report["ok"] else "check: ok")
    return 0 if report["ok"] else 1


def _cmd_remove(args: argparse.Namespace) -> int:
    ledger = load_ledger(args.ledger)
    entry = ledger.remove(args.nodeid)
    save_ledger(ledger, args.ledger)
    print(f"removed quarantine for {entry.nodeid}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="flakeledger", description=__doc__)
    parser.add_argument("--ledger", default=DEFAULT_LEDGER, help=f"ledger path (default: {DEFAULT_LEDGER})")
    parser.add_argument("--history", default=None, help="history path (default: next to the ledger)")
    parser.add_argument("--today", default=None, metavar="YYYY-MM-DD", help="override today (testing)")
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add", help="quarantine a test")
    add.add_argument("nodeid", help="pytest nodeid, e.g. tests/test_api.py::test_login")
    add.add_argument("--owner", required=True, help="who owns fixing the flake")
    add.add_argument("--reason", required=True, help="why the test is flaky")
    add.add_argument("--issue", required=True, help="issue URL or id tracking the fix")
    add.add_argument("--expires", default=None, metavar="YYYY-MM-DD", help="expiry date (first unquarantined day)")
    add.add_argument("--days", type=int, default=30, help="quarantine length in days if --expires is omitted (default: 30)")
    add.add_argument("--heal-threshold", type=int, default=DEFAULT_HEAL_THRESHOLD, help="consecutive passes that count as healed")
    add.set_defaults(func=_cmd_add)

    lst = sub.add_parser("list", help="list ledger entries")
    lst.set_defaults(func=_cmd_list)

    check = sub.add_parser("check", help="fail (exit 1) if any entry is expired")
    check.add_argument("--json", action="store_true", help="emit the report as JSON")
    check.set_defaults(func=_cmd_check)

    remove = sub.add_parser("remove", help="remove a quarantine entry")
    remove.add_argument("nodeid")
    remove.set_defaults(func=_cmd_remove)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except LedgerError as exc:
        print(f"flakeledger: {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"flakeledger: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
