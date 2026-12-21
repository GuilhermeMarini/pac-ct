"""When is a difference in the settings comparator still approved?

The rules (no I/O, no HTTP) come first, then `DecisionStore`, the file that
keeps them. A reviewer approves or rejects
a *row* of the comparison, and the decision has to survive the next reading
of the same relays without ever vouching for something nobody looked at.
The reasoning is in docs/superpowers/specs/2026-12-20-aprovar-diferencas-design.md,
section "Identity and matching rules".

A row is the set of cells `(relay name, raw value)` of one field, a value of
`None` meaning the relay lacks the field. A decision is keyed by relay name
plus the exact value, and applies by subset:

- a rejection holds while some rejected record is contained in the row;
- an approval holds while the row is contained in some approved record, so
  a relay that left the comparison does not reopen it;
- otherwise the row is pending, and `reviewed` names the cells of every saved
  record contained in the row, which tells the page which relays are the
  new ones. A relay nobody reviewed reopens the row.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pacct.paths import SETTINGS_DECISIONS_FILE, atomic_write_text

APPROVED = "approved"
REJECTED = "rejected"

# (relay name, raw value or None when the relay lacks the field)
Cell = tuple[str, str | None]
# (station_key, family, group, variable, field)
FieldKey = tuple[str, str, str, str, str]


@dataclass(frozen=True)
class Record:
    decision: str
    cells: frozenset[Cell]


@dataclass(frozen=True)
class Review:
    status: str | None
    reviewed: frozenset[Cell]


def station_key(name: str) -> str:
    """Station names compare without regard to case or spacing."""
    return " ".join(name.split()).casefold()


def review_of(records: Sequence[Record], row: frozenset[Cell]) -> Review:
    if any(r.decision == REJECTED and r.cells <= row for r in records):
        return Review(REJECTED, frozenset())
    if any(r.decision == APPROVED and row <= r.cells for r in records):
        return Review(APPROVED, frozenset())
    reviewed: frozenset[Cell] = frozenset()
    for r in records:
        if r.cells <= row:
            reviewed |= r.cells
    return Review(None, reviewed)


def apply_decision(
    records: Sequence[Record], row: frozenset[Cell], decision: str | None
) -> list[Record]:
    """Records after deciding `row`; `None` undoes the review.

    Only the records that govern the row are dropped. A record strictly
    inside the row is a smaller review that still stands.
    """
    if decision not in (APPROVED, REJECTED, None):
        raise ValueError(f"unknown decision: {decision!r}")
    kept = [
        r for r in records
        if not (r.decision == APPROVED and row <= r.cells)
        and not (r.decision == REJECTED and r.cells <= row)
    ]
    if decision is not None:
        kept.append(Record(decision, row))
    return kept


_VERSION = 1
_LOG = logging.getLogger(__name__)


def _cell_order(cell: Cell) -> tuple[str, bool, str]:
    # None (the relay lacks the field) sorts before every string.
    return (cell[0], cell[1] is not None, cell[1] or "")


class DecisionStore:
    """The decisions of every visitor, in one JSON file.

    Format: {"version": 1, "stations": {station_key: label},
    "records": [{"station", "family", "group", "variable", "field",
    "decision", "cells": [[relay, value_or_null], ...]}]}

    Nothing is read until first use. A file that cannot be read is renamed
    aside (`<name>.corrupt-<time>`) and the store starts empty: a bad file
    must neither stop a comparison nor be overwritten, losing what was in it.
    """

    def __init__(self, path: Path, logger: logging.Logger | None = None) -> None:
        self._path = path
        self._log = logger or _LOG
        self._lock = threading.Lock()
        self._loaded = False
        self._records: dict[FieldKey, list[Record]] = {}
        self._labels: dict[str, str] = {}
        # Set when an unreadable file could not be moved aside: reads keep
        # working on an empty store, but writing would destroy that file.
        self._readonly = False

    def records(self, key: FieldKey) -> list[Record]:
        with self._lock:
            self._load()
            return list(self._records.get(key, ()))

    def stations(self) -> list[str]:
        """The labels of the stations that still have a decision. A label
        stays in the file once written, but a station whose decisions were
        all undone is no longer one to suggest."""
        with self._lock:
            self._load()
            live = {key[0] for key in self._records}
            return sorted((label for k, label in self._labels.items() if k in live),
                          key=str.casefold)

    def decide(
        self, key: FieldKey, row: frozenset[Cell], decision: str | None,
        station_label: str,
    ) -> Review:
        with self._lock:
            self._load()
            if self._readonly:
                raise OSError(
                    f"{self._path} está ilegível e não pôde ser posto de lado; "
                    "decisão não gravada"
                )
            new = apply_decision(self._records.get(key, ()), row, decision)
            records = dict(self._records)
            if new:
                records[key] = new
            else:
                records.pop(key, None)
            labels = dict(self._labels)
            if decision is not None:
                labels.setdefault(key[0], station_label.strip())
            # Save first, swap in after: a failed save leaves memory as it was.
            self._save(records, labels)
            self._records, self._labels = records, labels
            return review_of(new, row)

    # -- file ---------------------------------------------------------------

    def _load(self) -> None:
        """Read the file once.

        `_loaded` is set only on the way out of a state the store can stay in:
        loaded, no file, or the file set aside (or read-only when it could not
        be). Anything else raises with `_loaded` still False, so the next call
        tries again and no decision is saved over a file nobody read.
        """
        if self._loaded:
            return
        try:
            raw = self._path.read_bytes()
        except FileNotFoundError:
            self._loaded = True
            return
        except OSError as exc:
            self._set_aside(exc)
            self._loaded = True
            return
        try:
            # Decoding belongs here and not with the read: a file that is not
            # UTF-8 raises `UnicodeDecodeError`, a `ValueError`. `utf-8-sig`
            # takes Notepad's byte-order mark as what it is, not as damage.
            records, labels = self._parse(json.loads(raw.decode("utf-8-sig")))
        except Exception as exc:
            self._set_aside(exc)
            self._loaded = True
            return
        self._records, self._labels = records, labels
        self._loaded = True

    @staticmethod
    def _parse(doc: object) -> tuple[dict[FieldKey, list[Record]], dict[str, str]]:
        if not isinstance(doc, dict) or doc.get("version") != _VERSION:
            raise ValueError("unexpected shape or version")
        labels = doc["stations"]
        if not isinstance(labels, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in labels.items()
        ):
            raise ValueError("bad stations")
        records: dict[FieldKey, list[Record]] = {}
        for item in doc["records"]:
            parts = [item[f] for f in ("station", "family", "group", "variable", "field")]
            decision = item["decision"]
            if decision not in (APPROVED, REJECTED) or not all(isinstance(p, str) for p in parts):
                raise ValueError("bad record")
            key: FieldKey = (parts[0], parts[1], parts[2], parts[3], parts[4])
            cells = frozenset((str(n), None if v is None else str(v)) for n, v in item["cells"])
            records.setdefault(key, []).append(Record(decision, cells))
        return records, dict(labels)

    def _set_aside(self, exc: Exception) -> None:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = self._path.with_name(f"{self._path.name}.corrupt-{stamp}")
        n = 0
        while target.exists():
            n += 1
            target = self._path.with_name(f"{self._path.name}.corrupt-{stamp}-{n}")
        try:
            os.replace(self._path, target)
        except OSError as err:
            self._log.warning(
                "decisions file %s unreadable (%s) and could not be set aside (%s); "
                "starting empty and read-only", self._path, exc, err,
            )
            self._readonly = True
            return
        self._log.warning(
            "decisions file %s unreadable (%s); set aside as %s and starting empty",
            self._path, exc, target.name,
        )

    def _save(self, records: dict[FieldKey, list[Record]], labels: dict[str, str]) -> None:
        out = []
        for (station, family, group, variable, field), recs in sorted(records.items(), key=lambda kv: kv[0]):
            for r in recs:
                out.append({
                    "station": station, "family": family, "group": group,
                    "variable": variable, "field": field, "decision": r.decision,
                    "cells": [list(c) for c in sorted(r.cells, key=_cell_order)],
                })
        doc = {"version": _VERSION, "stations": labels, "records": out}
        self._path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self._path, json.dumps(doc, ensure_ascii=False, indent=1))


_default: DecisionStore | None = None
_default_lock = threading.Lock()


def default_store() -> DecisionStore:
    """The process-wide store: decisions are shared by every visitor."""
    global _default
    with _default_lock:
        if _default is None:
            _default = DecisionStore(SETTINGS_DECISIONS_FILE)
        return _default
