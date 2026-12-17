"""Where a relay of the file is on the network, as far as the project knows.

What the "Comparar com relé online" panel comes filled with, and why. The
file's own address comes first, unless it is the one every SEL relay leaves the
factory with; then the SCD's, when exactly one of its IEDs can be this relay;
then nothing, because an address somebody has to type is better than one that
answers and is another relay. Measured on one station: 18 of the RDB's 30
relays have the factory address and the SCD names 28 of the 30 without
ambiguity; the 10 with an address of their own all agree with the SCD.

Not `web/glv/scd_ieds.match`, which answers the opposite question. That one
has the address and looks for the IED; here the address is what is missing, and
the name is matched more loosely -- QuickSet users append the bay to it
(`LT1_UPC1 LT SAO JOAO`) -- which is affordable because the reading then checks
model and RID before anything is compared.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from py61850.scl import SclDocument
from sellib.settings import parse_settings_file

FACTORY_IP = "192.168.1.2"

FROM_FILE = "arquivo"
FROM_SCD = "scd"


@dataclass(frozen=True)
class Target:
    ip: str                     # what the field comes with, "" for nothing
    source: str                 # FROM_FILE, FROM_SCD or ""
    options: tuple[str, ...]    # every address the SCD gives that IED
    file_ip: str
    emmsfs: str                 # "Y", "N" or "" -- the file's, not the relay's


def scd_addresses(doc: SclDocument) -> dict[str, tuple[str, ...]]:
    """Every IED with an address, and all of its addresses: a relay on the
    station bus and on the process bus has one on each, and only the visitor
    knows which of the two they are plugged into."""
    found: dict[str, list[str]] = {}
    for ap in doc.communication.connected_aps():
        ip = ap.address.ip
        if ip and ip not in found.setdefault(ap.ied_name, []):
            found[ap.ied_name].append(ip)
    return {ied: tuple(ips) for ied, ips in found.items() if ips}


def emmsfs_of(relay_dir: Path) -> str:
    """The file's "MMS file services" setting. It informs and never blocks: of
    the relays measured, two had N in the file and Y in the device."""
    files = {p.name.lower(): p for p in relay_dir.iterdir()}
    for name in ("set_p5.txt", "set_p1.txt"):
        if name in files:
            for line in parse_settings_file(files[name]).lines:
                if line.key.upper() == "EMMSFS":
                    return line.value.strip().upper()
    return ""


def _ied_of(relay_name: str, ieds: Iterable[str]) -> str | None:
    """The one IED whose name is the relay's, or starts it and ends where a
    word ends. Two that fit are none."""
    relay = relay_name.strip().casefold()
    starts = []
    for ied in ieds:
        name = ied.casefold()
        if name == relay:
            return ied
        if name and relay.startswith(name) and not relay[len(name)].isalnum():
            starts.append(ied)
    return starts[0] if len(starts) == 1 else None


def choose(relay_name: str, file_ip: str,
           scds: Iterable[Mapping[str, tuple[str, ...]]], emmsfs: str = "") -> Target:
    """`scds` is consumed only as far as needed: each one costs the caller a
    parse, 0.6 to 1.2 s on a real 22 MB SCD."""
    if file_ip and file_ip != FACTORY_IP:
        return Target(file_ip, FROM_FILE, (), file_ip, emmsfs)
    for addresses in scds:
        ied = _ied_of(relay_name, addresses)
        ips = tuple(ip for ip in addresses[ied] if ip != FACTORY_IP) if ied else ()
        if ips:
            return Target(ips[0], FROM_SCD, ips, file_ip, emmsfs)
    return Target("", "", (), file_ip, emmsfs)
