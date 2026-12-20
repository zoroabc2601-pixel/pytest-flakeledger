"""Core ledger logic for pytest-flakeledger.

Pure standard library. The ledger is a committed JSON file describing
quarantined flaky tests. Every entry must carry an owner, a reason, an
issue reference, and an expiry date — quarantine without an expiry is
how flaky tests get forgotten forever, so the format refuses it.

Run history (consecutive-pass streaks) lives in a separate local JSON
file so CI machines can update streaks without dirtying the committed
ledger; ``--flakeledger-update`` folds healed entries back into the
ledger explicitly.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
DEFAULT_HEAL_THRESHOLD = 5

REQUIRED_FIELDS = ("nodeid", "owner", "reason", "issue", "quarantined_on", "expires_on")


class LedgerError(ValueError):
    """Raised when a ledger or history file is malformed."""


def _parse_date(value: Any, field_name: str, nodeid: str) -> date:
    if not isinstance(value, str):
        raise LedgerError(f"entry {nodeid!r}: {field_name} must be an ISO date string")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise LedgerError(f"entry {nodeid!r}: {field_name} {value!r} is not a valid ISO date") from exc


@dataclass(frozen=True)
class Entry:
    nodeid: str
    owner: str
    reason: str
    issue: str
    quarantined_on: date
    expires_on: date
    heal_threshold: int = DEFAULT_HEAL_THRESHOLD

    def __post_init__(self) -> None:
        # Validate here, not only in from_dict: the CLI constructs Entry
        # directly, and must never write a ledger it would refuse to load
        # (e.g. `add --days -5` or `--heal-threshold 0`).
        for name in ("nodeid", "owner", "reason", "issue"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise LedgerError(
                    f"entry {self.nodeid!r}: {name} must be a non-empty string")
        for name in ("quarantined_on", "expires_on"):
            value = getattr(self, name)
            if not isinstance(value, date) or isinstance(value, datetime):
                raise LedgerError(
                    f"entry {self.nodeid!r}: {name} must be a date")
        if self.expires_on <= self.quarantined_on:
            raise LedgerError(
                f"entry {self.nodeid!r}: expires_on {self.expires_on} must be "
                f"after quarantined_on {self.quarantined_on}")
        if (not isinstance(self.heal_threshold, int)
                or isinstance(self.heal_threshold, bool)
                or self.heal_threshold < 1):
            raise LedgerError(
                f"entry {self.nodeid!r}: heal_threshold must be a positive integer")

    def is_pending(self, today: date) -> bool:
        """Quarantine has not started yet (future date / clock skew)."""
        return today < self.quarantined_on

    def is_expired(self, today: date) -> bool:
        """Expiry is inclusive-exclusive: on expires_on the entry is dead.

        The expiry date is the first day the quarantine no longer applies,
        matching how teams write "quarantined until 2027-01-15".
        """
        return today >= self.expires_on

    def days_left(self, today: date) -> int:
        return (self.expires_on - today).days

    def to_dict(self) -> dict[str, Any]:
        return {
            "nodeid": self.nodeid,
            "owner": self.owner,
            "reason": self.reason,
            "issue": self.issue,
            "quarantined_on": self.quarantined_on.isoformat(),
            "expires_on": self.expires_on.isoformat(),
            "heal_threshold": self.heal_threshold,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "Entry":
        if not isinstance(raw, dict):
            raise LedgerError(f"ledger entry must be an object, got {type(raw).__name__}")
        nodeid = raw.get("nodeid", "<missing nodeid>")
        for name in REQUIRED_FIELDS:
            if name not in raw or raw[name] in ("", None):
                raise LedgerError(f"entry {nodeid!r}: missing required field {name!r}")
        for name in ("nodeid", "owner", "reason", "issue"):
            if not isinstance(raw[name], str):
                raise LedgerError(
                    f"entry {nodeid!r}: {name} must be a string, "
                    f"got {type(raw[name]).__name__}")
        return cls(
            nodeid=raw["nodeid"],
            owner=raw["owner"],
            reason=raw["reason"],
            issue=raw["issue"],
            quarantined_on=_parse_date(raw["quarantined_on"], "quarantined_on", str(nodeid)),
            expires_on=_parse_date(raw["expires_on"], "expires_on", str(nodeid)),
            heal_threshold=raw.get("heal_threshold", DEFAULT_HEAL_THRESHOLD),
        )


@dataclass
class Ledger:
    entries: list[Entry] = field(default_factory=list)

    def by_nodeid(self) -> dict[str, Entry]:
        return {e.nodeid: e for e in self.entries}

    def get(self, nodeid: str) -> Entry | None:
        for entry in self.entries:
            if entry.nodeid == nodeid:
                return entry
        return None

    def active(self, today: date) -> list[Entry]:
        return [e for e in self.entries
                if not e.is_expired(today) and not e.is_pending(today)]

    def pending(self, today: date) -> list[Entry]:
        """Entries whose quarantine starts in the future (clock skew)."""
        return [e for e in self.entries if e.is_pending(today)]

    def expired(self, today: date) -> list[Entry]:
        return [e for e in self.entries if e.is_expired(today)]

    def add(self, entry: Entry) -> None:
        if self.get(entry.nodeid) is not None:
            raise LedgerError(f"entry for {entry.nodeid!r} already exists; remove it first")
        self.entries.append(entry)

    def remove(self, nodeid: str) -> Entry:
        entry = self.get(nodeid)
        if entry is None:
            raise LedgerError(f"no ledger entry for {nodeid!r}")
        self.entries.remove(entry)
        return entry

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "entries": [e.to_dict() for e in sorted(self.entries, key=lambda e: e.nodeid)],
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "Ledger":
        if not isinstance(raw, dict):
            raise LedgerError("ledger root must be a JSON object")
        version = raw.get("schema_version")
        if version != SCHEMA_VERSION:
            raise LedgerError(f"unsupported ledger schema_version {version!r}; expected {SCHEMA_VERSION}")
        raw_entries = raw.get("entries")
        if not isinstance(raw_entries, list):
            raise LedgerError("ledger 'entries' must be a list")
        entries = [Entry.from_dict(item) for item in raw_entries]
        seen: set[str] = set()
        for entry in entries:
            if entry.nodeid in seen:
                raise LedgerError(f"duplicate ledger entry for {entry.nodeid!r}")
            seen.add(entry.nodeid)
        return cls(entries=entries)


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise LedgerError(f"duplicate JSON key {key!r}")
        obj[key] = value
    return obj


def _load_json(path: str | Path) -> Any | None:
    """Parsed JSON, or None if the file does not exist.

    Every failure mode of a hand-edited or torn file — invalid UTF-8,
    a directory where the file should be, duplicate keys, a UTF-8 BOM
    from a Windows editor — surfaces as LedgerError, never a raw
    UnicodeDecodeError/OSError traceback.
    """
    p = Path(path)
    if not p.exists():
        return None
    try:
        # utf-8-sig transparently accepts an optional BOM.
        text = p.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise LedgerError(f"{p}: cannot read file: {exc}") from exc
    try:
        return json.loads(text, object_pairs_hook=_no_duplicate_keys)
    except json.JSONDecodeError as exc:
        raise LedgerError(f"{p}: invalid JSON: {exc}") from exc
    except LedgerError as exc:
        raise LedgerError(f"{p}: {exc}") from exc


def _save_json(payload: dict[str, Any], path: str | Path) -> None:
    """Write JSON atomically: temp file in the same directory, fsync,
    then os.replace. A crash or a concurrent writer can leave the old
    file or the new file, never a torn half-written one."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=p.parent, prefix=p.name + ".",
                                    suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        if p.exists():
            os.chmod(tmp_name, p.stat().st_mode)
        os.replace(tmp_name, p)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_ledger(path: str | Path) -> Ledger:
    raw = _load_json(path)
    return Ledger() if raw is None else Ledger.from_dict(raw)


def save_ledger(ledger: Ledger, path: str | Path) -> None:
    _save_json(ledger.to_dict(), path)


@dataclass
class History:
    """Consecutive-pass streaks per nodeid, from local run history."""

    streaks: dict[str, int] = field(default_factory=dict)
    last_outcome: dict[str, str] = field(default_factory=dict)

    def record(self, nodeid: str, passed: bool) -> int:
        """Record one run outcome; returns the new streak."""
        if passed:
            self.streaks[nodeid] = self.streaks.get(nodeid, 0) + 1
            self.last_outcome[nodeid] = "passed"
        else:
            self.streaks[nodeid] = 0
            self.last_outcome[nodeid] = "failed"
        return self.streaks[nodeid]

    def streak(self, nodeid: str) -> int:
        return self.streaks.get(nodeid, 0)

    def healed(self, ledger: Ledger) -> list[Entry]:
        """Entries whose pass streak reached their heal threshold."""
        return [e for e in ledger.entries if self.streak(e.nodeid) >= e.heal_threshold]

    def prune(self, ledger: Ledger) -> None:
        """Drop streaks for nodeids no longer in the ledger."""
        live = {e.nodeid for e in ledger.entries}
        self.streaks = {k: v for k, v in self.streaks.items() if k in live}
        self.last_outcome = {k: v for k, v in self.last_outcome.items() if k in live}

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "streaks": dict(sorted(self.streaks.items())),
            "last_outcome": dict(sorted(self.last_outcome.items())),
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "History":
        if not isinstance(raw, dict):
            raise LedgerError("history root must be a JSON object")
        if raw.get("schema_version") != SCHEMA_VERSION:
            raise LedgerError(f"unsupported history schema_version {raw.get('schema_version')!r}")
        streaks = raw.get("streaks", {})
        if not isinstance(streaks, dict) or not all(
            isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and v >= 0
            for k, v in streaks.items()
        ):
            raise LedgerError("history 'streaks' must map nodeids to non-negative integers")
        last = raw.get("last_outcome", {})
        if not isinstance(last, dict) or not all(v in ("passed", "failed") for v in last.values()):
            raise LedgerError("history 'last_outcome' values must be 'passed' or 'failed'")
        return cls(streaks=dict(streaks), last_outcome=dict(last))


def load_history(path: str | Path) -> History:
    raw = _load_json(path)
    return History() if raw is None else History.from_dict(raw)


def save_history(history: History, path: str | Path) -> None:
    _save_json(history.to_dict(), path)


def merge_history(existing: History, current: History,
                  recorded: set[str]) -> History:
    """Merge a just-finished run's history over the file's current state.

    Streaks for nodeids this run recorded win; streaks another writer
    (a parallel CI shard sharing the history file) recorded for other
    nodeids are preserved instead of being overwritten by our stale
    copy. Same-nodeid conflicts resolve to this run — see README.
    """
    streaks = dict(existing.streaks)
    last = dict(existing.last_outcome)
    for nodeid in recorded:
        if nodeid in current.streaks:
            streaks[nodeid] = current.streaks[nodeid]
        if nodeid in current.last_outcome:
            last[nodeid] = current.last_outcome[nodeid]
    return History(streaks=streaks, last_outcome=last)


def check_report(ledger: Ledger, history: History, today: date) -> dict[str, Any]:
    """Machine-readable status used by both the CLI and the plugin."""
    expired = ledger.expired(today)
    healed = [e for e in history.healed(ledger)
              if not e.is_expired(today) and not e.is_pending(today)]
    return {
        "today": today.isoformat(),
        "total": len(ledger.entries),
        "active": [e.nodeid for e in ledger.active(today)],
        "pending": [e.nodeid for e in ledger.pending(today)],
        "expired": [
            {"nodeid": e.nodeid, "owner": e.owner, "issue": e.issue, "expires_on": e.expires_on.isoformat()}
            for e in expired
        ],
        "healed": [
            {"nodeid": e.nodeid, "streak": history.streak(e.nodeid), "heal_threshold": e.heal_threshold}
            for e in healed
        ],
        "ok": not expired,
    }
