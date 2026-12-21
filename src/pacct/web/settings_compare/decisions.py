"""When is a difference in the settings comparator still approved?

The rules, and nothing else: no I/O, no HTTP. A reviewer approves or rejects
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

from collections.abc import Sequence
from dataclasses import dataclass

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
