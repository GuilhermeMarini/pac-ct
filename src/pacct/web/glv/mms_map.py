"""Relay Word bit -> MMS item, checked against the relay itself.

Two sources, in this order: the project SCD (the map AS BUILT) and the factory
table derived from the ICD. Neither of them is discovered on the relay -- the
bit's name lives in the SCL's `sAddr`, which the relay does NOT serve over
MMS. There is no equivalent of telnet's `TAR <name>` here, and there never
will be.

The FC does come from the relay: we match `LN$*$DO$DA` against the
GetLogicalDeviceDirectory. That resolves the FC and checks the entry at once.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

# The standard half comes from py61850 and the SEL half from sellib. An FC is
# the same FC whether it was read out of a file or matched against a live
# GetLogicalDeviceDirectory, and how a data attribute's descent is spelled is
# 61850-8-1's business; `is_boolean_status` and the two enum tests are a
# name-only heuristic measured against SEL's corpus, and stay SEL's.
from py61850 import da_parts
from py61850 import fc_read_rank as fc_rank
from sellib.scl.mms_tables import (
    is_boolean_status,
    is_enum_do,
    is_enum_status,
)


@dataclass(frozen=True)
class MmsPoint:
    bit: str
    ld: str            # full logical device name, e.g. QPC1_TFE_UPC1ANN
    container: str     # LN$FC -- the read unit
    child: str         # the DO inside the container
    item: str          # LN$FC$DO$DA
    # The path TO THE LEAF inside the child, e.g. ("stVal",) or
    # ("general",). Without it the decoder only knew how to read `stVal`, and
    # an ACD/ACT point -- 43 of the 222 addressable bits of LT2_UPC1 measured
    # on the corpus, `TRIP` among them -- entered the coverage and was NEVER
    # read. It has no default on purpose: a point built without saying what it
    # reads is exactly the bug.
    leaf: tuple
    # How to pull THIS bit out of the item's value, when the item carries
    # more than one. `None` on a boolean point (most of them), and then the
    # value read is the bit. On a decorated point -- `db:52A|52B?0:1:2:3` on a
    # `Pos$stVal` -- it is the `BitRule` that `mms_tables.decode_bit` applies.
    # The polling loop never does `int(bool(...))` on a point with a rule: a
    # Dbpos comes back from py61850 as the string "10", and `bool("00")` is
    # True.
    rule: object | None = None
    # The leaf's basic type out of the SCD (`BOOLEAN`, `Dbpos`), shown beside
    # the address when the user picks between several. `None` from the
    # factory table, which carries none.
    btype: str | None = None

    @property
    def ref(self) -> str:
        """`LD/LN$FC$DO$DA` -- what names this address on screen and on disk.

        The item alone is not unique: two LDs of one relay can each hold an
        `LLN0$ST$Loc$stVal`.
        """
        return f"{self.ld}/{self.item}"


@dataclass(frozen=True)
class Coverage:
    total: int
    mapped: int
    missing: tuple

    @property
    def fraction(self) -> float:
        return (self.mapped / self.total) if self.total else 0.0


@dataclass
class MmsMap:
    points: dict = field(default_factory=dict)
    source: str = ""
    # `BIT -> (MmsPoint, ...)` for every bit the relay serves at MORE than one
    # readable address, best-ranked first -- the chosen one is in `points`.
    # Measured on a 32-IED substation SCD: 30 to 457 bits per IED, most of
    # them a remote bit on both `RBGGIO` and the pulse `PRBGGIO`, which agree.
    # The ones that matter are those whose addresses differ in type, like a
    # SEL-2440's `DPCGGIO.DPCSO1` Dbpos beside the two BOOLEANs of RB01.
    alternatives: dict = field(default_factory=dict)

    def containers(self) -> dict:
        """`(ld, LN$FC) -> [MmsPoint]` -- how the map spreads over the relay.

        It used to be the read plan: grouping by container was what made the
        polling fit the budget when each reading cost one request (30 req /
        ~180 ms for the whole diagram against 170 / 739 ms bit by bit,
        measured on the bench 451). With py61850's `read_refs` -- one Read
        naming several leaves -- the cost stopped being counted in containers,
        and the plan is the list of leaves (see `transport/mms.py`). This here
        is left over as DIAGNOSTICS: how many `LN$FC` the map touches, and
        which.
        """
        out: dict = {}
        for p in self.points.values():
            out.setdefault((p.ld, p.container), []).append(p)
        return out

    def coverage(self, wanted) -> Coverage:
        wanted = {b.upper() for b in wanted}
        missing = tuple(sorted(b for b in wanted if b not in self.points))
        return Coverage(total=len(wanted), mapped=len(wanted) - len(missing),
                        missing=missing)


def ld_suffixes(lds, suffixes=None) -> dict:
    """`suffix -> full name`.

    When `suffixes` is given -- the SCD's `ld_inst` and/or the fallback
    table's `ld_suffix`, that is, exactly the suffixes the caller already
    knows it is looking for -- it matches each LD by `endswith`, longest
    suffix first. The order matters: without it, `CON` would be shadowed
    by `ON` whenever both are in the list of known suffixes.

    Without `suffixes` -- no caller uses this path today, kept only so as
    not to return rubbish -- it falls back to the common prefix across
    several LDs, and for a single LD it returns the identity: there is no
    second name to compare against, and guessing would be lying.
    """
    lds = list(lds)
    if not lds:
        return {}
    if suffixes:
        ordered = sorted({s for s in suffixes if s}, key=len, reverse=True)
        out: dict = {}
        for ld in lds:
            for suf in ordered:
                if ld.endswith(suf):
                    out[suf] = ld
                    break
        return out
    if len(lds) == 1:
        return {lds[0]: lds[0]}
    prefix = os.path.commonprefix(lds)
    return {ld[len(prefix):] or ld: ld for ld in lds}


def _fc_index(names) -> dict:
    """`(ln, "do$da_with_$")  -> [fc, ...]` -- an index of the whole
    directory, built once per set of names.

    Matching against a fixed list of FCs (what the original Task 5 did)
    only finds the FCs that are in that list; the directory is what rules.
    `SG` (setting group, 186 points in the corpus) would never be in
    FC_PREFERENCE and is still a real FC the relay serves -- this inversion
    resolves any FC present in the directory, catalogued or not.
    """
    index: dict = {}
    for name in names:
        parts = name.split("$")
        if len(parts) < 4:
            continue  # only a container (LN$FC) or LN$FC$DO, no DA
        ln, fc = parts[0], parts[1]
        rest = "$".join(parts[2:])  # "DO$DA" or "DO$SDI$DA" flattened
        index.setdefault((ln, rest), []).append(fc)
    return index


def _readable(sp) -> bool:
    """Can this `ScdPoint` be read as a bit?

    With no rule, the leaf has to be a boolean status. With a rule, an
    enumerated status -- it is the enumeration's value that carries the bits.
    A rule does not rescue a float or a command: the decoration says HOW to
    decode an enumeration, it does not turn a non-reading into a reading.
    """
    rule = getattr(sp, "rule", None)
    if rule is None:
        # `is_enum_do` is what stops a `Pos$stVal` coming in through the
        # boolean path: the DA alone does not separate an SPS from a DPS.
        # The TYPE is what separates them everywhere else: SEL's generic
        # `DPCGGIO.DPCSO1` is a DPC under a name no list of DOs will ever
        # hold, and its plain `db:RB01` passed the name test and was read
        # as a boolean. A plain Dbpos is readable -- `plain_bit` decodes it
        # -- but an INT32 or Enum `stVal` with no rule is not a bit at all
        # (measured on the substation SCD: 1,840 INT32 and 369 Enum plain
        # addresses, counters and modes).
        btype = getattr(sp, "btype", None)
        return (is_boolean_status(sp.da) and not is_enum_do(sp.do)
                and btype in PLAIN_BIT_BTYPES)
    return is_enum_status(sp.da)


# The basic types a plain (undecorated) address can be painted from. `None` is
# a type that did not resolve, which keeps the name-only gate above.
PLAIN_BIT_BTYPES = frozenset({None, "BOOLEAN", "Dbpos"})


def plain_bit(value):
    """The value read at a plain address -> `0`/`1`, or `None` for no reading.

    A BOOLEAN arrives as a `bool` and is the bit. A Dbpos arrives from py61850
    as a two-character string, and with no rule saying which bit it carries
    the only honest reading is "on or not": `"10"` (on) is 1, `"01"` (off)
    and `"00"` (intermediate) are 0. `"11"` is bad-state -- the relay itself
    saying the position cannot be trusted -- and stays indeterminate. This
    replaces `int(bool(value))`, under which every Dbpos was 1: measured on a
    SEL-2440 whose RB01 was 0, `DPCGGIO1.DPCSO1.stVal` answered `"00"` and
    the diagram painted the bit on.

    Anything else -- an integer, a float, a string of another shape -- is not
    a bit, and inventing one out of its truthiness is the bug this replaces.
    """
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, str) and len(value) == 2 and set(value) <= {"0", "1"}:
        return {"10": 1, "01": 0, "00": 0}.get(value)
    return None


def _rule_from_table(entry):
    """The `BitRule` of a factory-table row, or `None`.

    The row is JSON, so the rule arrives as a list -- `[alternatives, index,
    nbits]` -- and becomes again the same `BitRule` the SCD produces. A
    malformed row is `None`, that is, the point falls to the boolean gate
    instead of becoming an invented reading.
    """
    if len(entry) < 3 or not entry[2]:
        return None
    from sellib.scl.mms_tables import BitRule
    try:
        alternatives, index, nbits = entry[2]
        return BitRule(alternatives=tuple(int(a) for a in alternatives),
                       index=int(index), nbits=int(nbits))
    except (TypeError, ValueError):
        return None


def resolve_map(*, wanted, directory, ld_by_suffix, scd_points=None,
                scd_candidates=None, choices=None, table=None) -> MmsMap:
    """Builds the map of the requested bits. Only what the relay confirms
    it serves gets in.

    `scd_candidates` is `BIT -> (ScdPoint, ...)`, best first, as
    `sellib.scl.read.sel_address_candidates` hands it over; `scd_points` is
    the older one-address-per-bit form and is taken as a list of one. When
    the relay serves more than one readable candidate, the first wins unless
    `choices` (`BIT -> MmsPoint.ref`) names another of them, and all of them
    go into `MmsMap.alternatives` for the user to pick from. A choice naming
    an address that is no longer a candidate -- another SCD, another relay --
    is ignored rather than trusted.
    """
    wanted = {b.upper() for b in wanted}
    if scd_candidates is None:
        scd_candidates = {bit: (sp,) for bit, sp in (scd_points or {}).items()}
    choices = choices or {}
    points: dict = {}
    alternatives: dict = {}
    used_scd = used_table = False
    fc_index_by_suffix: dict = {}

    def _fc_candidates(ld_inst: str, ln: str, do: str, da_path: str) -> list:
        idx = fc_index_by_suffix.get(ld_inst)
        if idx is None:
            idx = _fc_index(directory.get(ld_inst) or ())
            fc_index_by_suffix[ld_inst] = idx
        return idx.get((ln, f"{do}${da_path}"), [])

    def _from_scd(bit: str, sp) -> MmsPoint | None:
        # Only what can be PAINTED as a bit gets in. With no rule, the
        # leaf has to be a BOOLEAN status (or a Dbpos, see `plain_bit`): an
        # `instMag.f` is a float, an `actVal` is a counter, an `Oper.ctlVal`
        # is a COMMAND -- `int(bool(x))` of any of them is not a bit reading,
        # it is invention. Beyond that the coverage would lie twice: counting
        # the point as covered and leaving `state.error` stuck at the
        # partial-read message while everything is fine.
        #
        # WITH a rule (`db:52A|52B?0:1:2:3`), the leaf has to be an
        # ENUMERATED status -- it is the enumeration's value that carries the
        # bits. Demanding the rule is the gate: `Pos$stVal` also passes
        # `is_boolean_status`, so a position point with no rule would come in
        # through the boolean path and come out as a breaker closed for ever.
        if not _readable(sp):
            return None
        ld = ld_by_suffix.get(sp.ld_inst)
        # `sAddr`'s `da` uses '.' to descend into a nested SDI (Task
        # 2, e.g. "Oper.ctlVal"); MMS joins EVERY level with '$'. Without
        # this swap "RBGGIO1$CO$SPCSO01$Oper.ctlVal" never matches the
        # directory, and the drop would be indistinguishable from "the
        # relay does not serve it". Today the boolean filter above only
        # lets a ONE-level leaf through, so the join is the identity -- it
        # stays because what can change is the filter, and not the rule of
        # how MMS spells a name.
        da_path = "$".join(da_parts(sp.da))
        candidates = _fc_candidates(sp.ld_inst, sp.ln, sp.do,
                                    da_path) if ld else []
        fc = min(candidates, key=fc_rank) if candidates else None
        if not fc:
            return None
        return MmsPoint(
            bit=bit, ld=ld, container=f"{sp.ln}${fc}", child=sp.do,
            item=f"{sp.ln}${fc}${sp.do}${da_path}",
            leaf=da_parts(sp.da), rule=getattr(sp, "rule", None),
            btype=getattr(sp, "btype", None))

    for bit in wanted:
        served: list = []
        for sp in scd_candidates.get(bit, ()):
            p = _from_scd(bit, sp)
            if p is not None and all(p.ref != q.ref for q in served):
                served.append(p)
        if served:
            chosen = next((p for p in served if p.ref == choices.get(bit)),
                          served[0])
            points[bit] = chosen
            if len(served) > 1:
                alternatives[bit] = tuple(served)
            used_scd = True
            continue
        # A bit whose SCD address is not readable may still have a usable
        # address in the factory table: falling back to it beats discarding
        # the bit because of the first source.
        if table is None:
            continue
        entry = table.bits.get(bit)
        if entry is None:
            continue
        # The table holds `[suffix, item]` or, on a decorated point,
        # `[suffix, item, [alternatives, index, nbits]]`. The two-element rows
        # are the overwhelming majority and go on being valid as they are --
        # the third is optional so as not to invalidate the published tables.
        suffix, item = entry[0], entry[1]
        rule = _rule_from_table(entry)
        ld = ld_by_suffix.get(suffix)
        names = directory.get(suffix) or ()
        if not ld or item not in names:
            continue
        parts = item.split("$")
        if len(parts) < 4:
            continue                      # with no DA there is nothing to read
        ln, fc, do = parts[0], parts[1], parts[2]
        leaf = tuple(parts[3:])
        if not (is_enum_status(leaf) if rule is not None
                else (is_boolean_status(leaf) and not is_enum_do(do))):
            continue
        points[bit] = MmsPoint(bit=bit, ld=ld, container=f"{ln}${fc}",
                               child=do, item=item, leaf=leaf, rule=rule)
        used_table = True

    source = ("scd+tabela" if used_scd and used_table
              else "scd" if used_scd else "tabela" if used_table else "")
    return MmsMap(points=points, source=source, alternatives=alternatives)
