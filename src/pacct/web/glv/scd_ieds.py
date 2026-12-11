"""Which IEDs an SCD carries, and which one a relay of the RDB is.

The two files come out of different tools and routinely spell the same relay
differently: on `samples/substation_demo`, 10 of the 27 relays in the RDB have
another name in the SCD (`QPC4_TR1_UPC1` against `QPC4_TR01_UPC1`). All ten
match by address. A relay whose address is not in the SCD either -- factory
settings, a readdressed panel, an SCD of another revision -- matches by
neither, and only the visitor can say which IED it is.

So the selection screen offers the list and pre-selects what `match` finds, and
`vb_source` asks the same `match` for a diagram opened with nothing selected.
One rule in one place: if the two disagreed, the row would name one relay and
the diagram would draw another.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from py61850.scl import SclDocument

# How an IED was found. Shown to the user as-is, hence in Portuguese.
BY_IP = "IP"
BY_NAME = "nome"


@dataclass(frozen=True)
class ScdIed:
    """One IED of the SCD, with what lets somebody recognise it in a list."""
    name: str
    ip: str = ""
    type: str = ""

    def to_dict(self) -> dict:
        return {"name": self.name, "ip": self.ip, "type": self.type}


def ieds_of(doc: SclDocument) -> tuple[ScdIed, ...]:
    """The document's IEDs, in its own order. An IED with no address is still
    listed: it is one that can ONLY be picked by hand."""
    ips = doc.communication.ip_by_ied()
    return tuple(ScdIed(name=name, ip=ips.get(name) or "",
                        type=header.type or "")
                 for name, header in doc.ied_headers.items())


def read(scd_path) -> tuple[ScdIed, ...] | None:
    """The IEDs of the SCD at `scd_path`, or `None` when it cannot be read.

    `None` and not an empty tuple, because an SCD with no IED in it and a file
    that is not an SCD send the user to different places. Parses on every call
    -- 0.6 to 1.2 s on a real 22 MB SCD -- so the caller keeps the answer.
    """
    try:
        doc = SclDocument.load(scd_path)
    except Exception:                            # pragma: no cover - defensive
        return None
    return ieds_of(doc) if doc is not None else None


def match(ieds: Iterable[ScdIed], *, relay_name: str, ip: str) -> tuple[str, str]:
    """`(IED name, how it was found)`, or `("", "")`.

    Address first. Offline there is no DEVID -- what the live MMS path falls
    back on, read off the relay itself -- and the IP is the one identifier both
    the selection screen and the SCD state outright. The RDB's relay name is
    only a hint.

    Nothing matching returns nothing. Picking an IED anyway would draw the
    NEIGHBOURING relay's map onto this diagram, and nothing about that would
    look wrong. That is also why an SCD with a single IED is not a match here:
    beside a 27-relay RDB it would claim all 27 rows.

    First wins on a duplicate address: an SCD naming one IP twice is a
    configuration error to report elsewhere, not one to resolve by picking the
    later device here.
    """
    ieds = tuple(ieds)
    if ip:
        for ied in ieds:
            if ied.ip == ip:
                return ied.name, BY_IP
    if relay_name:
        wanted = relay_name.upper()
        for ied in ieds:
            if ied.name.upper() == wanted:
                return ied.name, BY_NAME
    return "", ""
