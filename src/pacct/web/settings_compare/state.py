"""What one visitor has open, and the payloads the routes answer with.

Separate from `model.py` on the same grounds `gle_tabs` separates its two
halves: that module is `RelayModel`s in and rows out, and would lift out of
this repository unchanged. This one holds the per-session registry of RDBs and
the cache of normalised relays, so every function here takes the session's
lock along with the state.

It still imports nothing from `pacct.web` -- a lock and a dataclass are not
the web layer. The routes that call these are in `handler.py`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path

from sellib.rdb import RdbInfo, relay_meta
from sellib.selogic.catalog import (
    Family,
    family_from_relaytype,
    groups_for_family,
    is_relay_device,
)
from sellib.selogic.model import RelayModel, normalize_relay

from pacct.web.settings_compare import model
from pacct.web.settings_compare.decisions import (
    APPROVED,
    REJECTED,
    Cell,
    DecisionStore,
    FieldKey,
    Review,
    review_of,
    station_key,
)
from pacct.web.settings_compare.online import Reading


@dataclass(frozen=True)
class OnlineSource:
    """A source that is not a file of the project but a relay, read over MMS."""
    ip: str
    read_at: str        # "HH:MM"
    model: str          # "487E-5"
    rid: str
    matches: bool       # same model and RID as the file's relay
    # The groups the reading got WHOLE: read, with every line made out. Only
    # in one of these does a setting missing on the device say the relay lacks
    # it; anywhere else (read in part, refused, absent, never asked for) it is
    # a gap in the reading. Empty by default, which vouches for nothing.
    whole: tuple[str, ...] = ()


@dataclass
class SettingsCompareState:
    """RDBs the user loaded (referenced by their short sha256)."""
    rdbs: dict[str, RdbInfo] = field(default_factory=dict)
    # The relays read online, under the same keys as `rdbs`: each one is an
    # entry there as well, which is what lets `/diff` take it for a file.
    online: dict[str, OnlineSource] = field(default_factory=dict)
    # Every relay reading this visitor started, by its id.
    readings: dict[str, Reading] = field(default_factory=dict)
    # IED -> addresses of each SCD of the project, by sha256: what is asked of
    # it never changes, and parsing a real one takes about a second.
    scd_ips: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)
    # Cache of the normalised RelayModel by (rdb_sha, relay_name).
    relay_cache: dict[tuple[str, str], RelayModel] = field(default_factory=dict)



# -----------------------------------------------------------------------------
# Discovery helpers
# -----------------------------------------------------------------------------

@dataclass(frozen=True)
class SettingsRelay:
    name: str
    model: str | None
    ip: str | None


def _relays_of(info: RdbInfo) -> list[SettingsRelay]:
    """Every relay of the extraction, with or without a `.gle`.

    Walks `Relays/` instead of reading `info.relays` on the same grounds as
    `sellib.dnp_map.discover`: `sellib.rdb` builds a `RelayEntry` only for a
    relay that owns a `.gle`, so a relay with settings and no diagram never
    reached this tool. Measured on two RDBs of one station, each with a
    SEL-2440 and a SEL-2414: `info.relays` is empty for both files. The model
    and the address come from `relay_meta`, the function `sellib.rdb` builds
    a `RelayEntry` with, so a relay that does own a `.gle` reads the same
    either way.

    This listing is also the gate on a relay name taken from a request: the
    name becomes a path, and only a directory found here resolves.
    """
    relays_dir = info.extract_dir / "Relays"
    if not relays_dir.is_dir():
        return []
    out = []
    for d in sorted(relays_dir.iterdir(), key=lambda p: p.name):
        if d.is_dir():
            model, ip = relay_meta(info.extract_dir, d.name)
            out.append(SettingsRelay(name=d.name, model=model, ip=ip))
    return out


def file_relay(st: SettingsCompareState, lock, rdb_key: object,
               relay_name: object) -> tuple[RdbInfo, SettingsRelay] | None:
    """One relay of one of the project's FILES, or None. A relay read online is
    a source of the diff and not a file, so it is not found here."""
    with lock:
        info = (st.rdbs.get(rdb_key) if isinstance(rdb_key, str)
                and rdb_key not in st.online else None)
    if info is None:
        return None
    relay = next((r for r in _relays_of(info) if r.name == relay_name), None)
    return (info, relay) if relay is not None else None


def _get_or_normalize_relay(
    st: SettingsCompareState, lock, rdb_key: str, relay_name: str,
) -> RelayModel | None:
    """Read and normalise one relay of an RDB (cache key (rdb_sha, name))."""
    with lock:
        info = st.rdbs.get(rdb_key)
    if info is None:
        return None
    cache_key = (info.sha256, relay_name)
    with lock:
        cached = st.relay_cache.get(cache_key)
    if cached is not None:
        return cached

    # Find the relay among the extraction's own directories and infer the
    # family. Never `info.extract_dir / "Relays" / relay_name` first: the name
    # is the client's.
    target_entry = next((r for r in _relays_of(info) if r.name == relay_name), None)
    if target_entry is None:
        return None
    fam = family_from_relaytype(target_entry.model)
    if fam is None:
        return None
    relay_dir = info.extract_dir / "Relays" / relay_name
    if not relay_dir.is_dir():
        return None
    # `normalized`, not `model`: at module scope that name is now the sibling
    # module, and a local shadowing it here would be a trap for the next edit.
    normalized = normalize_relay(relay_dir, fam, relay_name=relay_name)
    with lock:
        st.relay_cache[cache_key] = normalized
    return normalized


def register_online(st: SettingsCompareState, lock, key: str,
                    extract_dir: Path, source: OnlineSource) -> None:
    """Make a relay read online a source of this session, under `key`.

    `extract_dir` is laid out like an extracted RDB, so from here on nothing
    but the column title knows the difference. The key stands in for the
    sha256 because it is what the normalised relay is cached by, and two
    readings of one relay are two different things.
    """
    info = RdbInfo(rdb_path=extract_dir, extract_dir=extract_dir, sha256=key,
                   reused=False, relays=[], display_name=source.ip)
    with lock:
        st.rdbs[key] = info
        st.online[key] = source


def start_reading(st: SettingsCompareState, lock, reading: Reading) -> list[Reading]:
    """Make `reading` the one that is running: whoever starts again is no longer
    looking at the last one. Returns the ones it has to wait for, those talking
    to the same relay. One at another address is not waited for: it is often the
    wrong IP just corrected, hanging until it times out."""
    with lock:
        running = list(st.readings.values())
        st.readings[reading.id] = reading
    for other in running:
        other.cancel()
    return [other for other in running if other.ip == reading.ip]


def reading_status(st: SettingsCompareState, lock, reading: Reading) -> dict:
    """The reading's snapshot and, once there is something to compare, the key
    `/diff` knows it by.

    It becomes a source here, when its end is first reported, and not on the
    reading's own thread: a poll landing between the last file and the
    registration would be told "done" about a key that does not exist yet.
    """
    snap = reading.snapshot()
    key = None
    if snap["state"] in ("done", "incomplete"):
        key = f"online-{reading.id}"
        with lock:
            known = key in st.online
        if not known:
            register_online(st, lock, key, reading.extract_dir, OnlineSource(
                ip=snap["ip"], read_at=snap["read_at"], model=snap["found"]["model"],
                rid=snap["found"]["rid"], matches=snap["matches"],
                whole=tuple(row["key"] for row in snap["rows"]
                            if row["state"] == "ok" and not row["note"])))
    return {**snap, "key": key}


def rdb_summary(rdb_key: str, info: RdbInfo, kind: str = "rdb") -> dict:
    """Summary of one source file for the frontend payload.

    `kind` is the library's (`rdb` for QuickSet, `grx` for SEL Grid): the
    extraction is the same shape either way, so it is the one thing the
    `RdbInfo` cannot say for itself."""
    relays = []
    for r in _relays_of(info):
        fam = family_from_relaytype(r.model)
        relays.append({
            "name": r.name,
            "model": r.model,
            "ip": r.ip,
            "family": fam,                  # None if it is not a protection relay
            "is_relay": is_relay_device(r.model),
        })
    return {
        "key": rdb_key,
        "sha256": info.sha256,
        "filename": info.display_name,
        "kind": kind,
        "reused": info.reused,
        "relays": relays,
    }


def list_groups_for_relays(
    st: SettingsCompareState, lock,
    rdb_relays: list[tuple[str, str]],
) -> tuple[Family | None, list[dict]]:
    """Given a set of (rdb_key, relay_name), return the common family and
    the list of groups (catalogue) with `present` telling whether the group
    exists in every selected relay."""
    if not rdb_relays:
        return None, []
    models: list[RelayModel] = []
    for rdb_key, relay_name in rdb_relays:
        m = _get_or_normalize_relay(st, lock, rdb_key, relay_name)
        if m is None:
            return None, []
        models.append(m)
    fams = {m.family for m in models}
    if len(fams) != 1:
        return None, []
    fam = next(iter(fams))

    catalog = groups_for_family(fam)
    out = []
    for g in catalog:
        present_in = [g.key in m.groups for m in models]
        out.append({
            "key": g.key,
            "label": g.label,
            "file": g.file_basename,
            "has_logic": g.has_logic,
            "present_in_all": all(present_in),
            "present_in_any": any(present_in),
            "present_count": sum(present_in),
            "total": len(models),
        })
    return fam, out


# -----------------------------------------------------------------------------
# The diff, and the decisions on it
# -----------------------------------------------------------------------------

@dataclass(frozen=True)
class _DiffContext:
    """What judging one row needs besides the row: `/diff` and `decide` build a
    variable's payload from the same one, so no rule has a second copy."""
    family: Family
    station: str                        # the station KEY; "" is no station
    rdb_filenames: dict[str, str]       # rdb_key -> the name shown
    online: dict[str, OnlineSource]     # rdb_key -> the relay read over MMS
    decisions: DecisionStore | None


def _open_diff(
    st: SettingsCompareState, lock, relay_refs: list[dict], station: str,
    decisions: DecisionStore | None, on_progress=None,
) -> tuple[list[tuple[str, RelayModel]], _DiffContext] | str:
    """The comparison's normalised relays and its context, or why there is none."""
    models: list[tuple[str, RelayModel]] = []
    for i, ref in enumerate(relay_refs):
        rdb_key = ref["rdb_key"]
        relay_name = ref["relay_name"]
        if on_progress is not None:
            on_progress(i, len(relay_refs) or 1, f"Lendo ajustes: {relay_name}")
        m = _get_or_normalize_relay(st, lock, rdb_key, relay_name)
        if m is None:
            return f"rele nao encontrado: {rdb_key}/{relay_name}"
        key = f"{rdb_key}|{relay_name}"
        models.append((key, m))

    # Common family (should already have been validated in the UI)
    fams = {m.family for _, m in models}
    if len(fams) != 1:
        return "selecao de reles cruza familias diferentes"

    # Fill rdb_filename in the cells -- we need the RDB info
    with lock:
        rdb_filenames = {
            rk: st.rdbs[rk].display_name if rk in st.rdbs else ""
            for rk in {ref["rdb_key"] for ref in relay_refs}
        }
        online = {ref["rdb_key"]: st.online[ref["rdb_key"]]
                  for ref in relay_refs if ref["rdb_key"] in st.online}
    return models, _DiffContext(
        family=next(iter(fams)), station=station_key(station),
        rdb_filenames=rdb_filenames, online=online, decisions=decisions)


def _sided(ctx: _DiffContext, fr: model.FieldRow) -> str:
    """MISSING says one side does not have it; with the device on one of
    the sides, which one it is is the whole question."""
    if fr.verdict != "MISSING" or len(ctx.online) != 1:
        return fr.verdict
    on_relay = any(c.present and c.relay.split("|")[0] in ctx.online for c in fr.cells)
    return "ONLY_ONLINE" if on_relay else "ONLY_FILE"


def _worst(ctx: _DiffContext, fields: list[model.FieldRow]) -> str:
    """The worst verdict of `fields` as `model` ranks them, EQUAL for none.

    Between files a missing field outranks a different one. Here it must
    not: the one-sided settings are left out of a tab's number and have a
    filter of their own, and would take the difference with them."""
    worst = max((fr.verdict for fr in fields), key=model.verdict_severity,
                default="EQUAL")
    if worst != "MISSING" or len(ctx.online) != 1:
        return worst
    both = [fr for fr in fields if fr.verdict not in ("MISSING", "EQUAL")]
    if both:
        return max(both, key=lambda fr: model.verdict_severity(fr.verdict)).verdict
    return next(_sided(ctx, fr) for fr in fields if fr.verdict == "MISSING")


def _cell(c: model.CellPayload) -> Cell:
    return (c.label, c.value if c.present else None)


def _row(fr: model.FieldRow) -> frozenset[Cell]:
    """What a decision is about: each relay's name and the value it has."""
    return frozenset(_cell(c) for c in fr.cells)


def _field_key(ctx: _DiffContext, group: str, variable: str,
               fr: model.FieldRow) -> FieldKey:
    return (ctx.station, ctx.family, group, variable, fr.field_name)


def _decidable(ctx: _DiffContext, group: str, fr: model.FieldRow) -> bool:
    """Whether a decision on the row would record what somebody reviewed.

    Not with nothing to decide or no station to keep it under. Not with the
    device read being another relay: both columns carry the file relay's
    name, so its values would be recorded as that relay's. And not for a
    setting only the file has, unless the relay read that group whole: read
    in part, refused, absent or never asked for, the missing setting is a gap
    in the reading, not the relay lacking it.
    """
    sided = _sided(ctx, fr)
    if sided == "EQUAL" or not ctx.station:
        return False
    if not all(src.matches for src in ctx.online.values()):
        return False
    # ONLY_FILE exists only with exactly one source online (`_sided`).
    return not (sided == "ONLY_FILE"
                and not all(group in src.whole for src in ctx.online.values()))


def _review(ctx: _DiffContext, group: str, variable: str,
            fr: model.FieldRow) -> Review | None:
    """The row's review, or None when it cannot be decided. With no store
    nothing can be recorded, so nothing is decidable either."""
    if ctx.decisions is None or not _decidable(ctx, group, fr):
        return None
    return review_of(ctx.decisions.records(_field_key(ctx, group, variable, fr)),
                     _row(fr))


def _status(ctx: _DiffContext, fields: list[model.FieldRow],
            reviews: list[Review | None]) -> str:
    """REJECTED when a field is; APPROVED when one is and none is left to
    review; otherwise the worst verdict of the fields still to review, which
    with no decisions at all is `worst_verdict`."""
    decided = [rv.status if rv is not None else None for rv in reviews]
    if REJECTED in decided:
        return "REJECTED"
    pending = [fr for fr, d in zip(fields, decided, strict=True)
               if fr.verdict != "EQUAL" and d is None]
    if not pending and APPROVED in decided:
        return "APPROVED"
    return _worst(ctx, pending)


def _field_payload(ctx: _DiffContext, fr: model.FieldRow,
                   rv: Review | None) -> dict:
    sided = _sided(ctx, fr)
    return {
        "name": fr.field_name,
        "kind": fr.kind,
        "verdict": sided,
        "note": fr.note if sided == fr.verdict else None,
        "review": rv.status if rv is not None else None,
        "reviewed": ([c.relay for c in fr.cells if _cell(c) in rv.reviewed]
                     if rv is not None else []),
        "decidable": rv is not None,
        "cells": [
            {
                "relay": c.relay,
                "label": c.label,
                "rdb_filename": ctx.rdb_filenames.get(c.relay.split("|")[0], ""),
                "value": c.value,
                "body": c.body,
                "comment": c.comment,
                "source_file": c.source_file,
                "source_lineno": c.source_lineno,
                "present": c.present,
            }
            for c in fr.cells
        ],
    }


def _var_payload(ctx: _DiffContext, group: str, vr: model.VariableRow) -> dict:
    reviews = [_review(ctx, group, vr.name, fr) for fr in vr.fields]
    return {
        "name": vr.name,
        "var_kind": vr.var_kind,
        "worst_verdict": _worst(ctx, vr.fields),
        "status": _status(ctx, vr.fields, reviews),
        "fields": [_field_payload(ctx, fr, rv)
                   for fr, rv in zip(vr.fields, reviews, strict=True)],
    }


def compute_diff_payload(
    st: SettingsCompareState, lock,
    relay_refs: list[dict],                # [{rdb_key, relay_name}]
    group_keys: list[str],
    on_progress=None,
    *,
    decisions: DecisionStore | None = None,
    station: str = "",
) -> dict:
    """Run the full diff and return a JSON-serialisable payload.

    `on_progress(feitos, total, etapa)` feeds the client's bar: normalising
    each relay's settings is the expensive part, and there are up to 5 relays
    per comparison.

    Each field says how it stands with the decisions kept under `station`
    (`review`, `reviewed`, `decidable`) and each variable its `status`. With
    no station, or no store to keep a decision in, nothing is decidable.
    """
    opened = _open_diff(st, lock, relay_refs, station, decisions, on_progress)
    if isinstance(opened, str):
        return {"error": opened}
    models, ctx = opened
    fam = ctx.family

    groups_out = []
    for gk in group_keys:
        rows = model.collect_variables(models, gk)

        # Group variables by section. Families/groups with no section
        # defined all fall into a single "_default" section (empty label --
        # the frontend renders no header for that one).
        sections_meta = model.R_SECTIONS.get((fam, gk))
        if sections_meta:
            buckets: dict[str, list[model.VariableRow]] = {s.key: [] for s in sections_meta}
            buckets[model.DEFAULT_SECTION.key] = []
            for vr in rows:
                sec = model.classify_variable(fam, gk, vr.name, vr.var_kind)
                buckets[sec.key].append(vr)
            ordered_sections = list(sections_meta) + [model.DEFAULT_SECTION]
            sections_out = [
                {
                    "key": sec.key,
                    "label": sec.label,
                    "variables": [_var_payload(ctx, gk, vr) for vr in buckets[sec.key]],
                }
                for sec in ordered_sections
                if buckets[sec.key]
            ]
        else:
            sections_out = [{
                "key": "_default",
                "label": "",
                "variables": [_var_payload(ctx, gk, vr) for vr in rows],
            }]

        groups_out.append({"key": gk, "sections": sections_out})

    # Also returns the group labels so the UI can show a pretty name.
    catalog = {g.key: g.label for g in groups_for_family(fam)}
    return {
        "family": fam,
        "station": station.strip() if ctx.station else None,
        "dialect": models[0][1].dialect,
        "relays": [
            {
                "key": k,
                "label": m.relay_name,
                "relaytype": m.relaytype,
                "rdb_filename": ctx.rdb_filenames.get(k.split("|")[0], ""),
                "online": (asdict(ctx.online[k.split("|")[0]])
                           if k.split("|")[0] in ctx.online else None),
            }
            for k, m in models
        ],
        "group_labels": catalog,
        "groups": groups_out,
    }


def decide(
    st: SettingsCompareState, lock, decisions: DecisionStore, *,
    station: str, relay_refs: list[dict], group: str, variable: str,
    field: str, decision: object,
) -> dict:
    """Approve, reject or (None) clear the decision on one field.

    Answers `{"variable": ...}` exactly as `/diff` now builds it, or
    `{"error": ...}` for a request that cannot be recorded. The values decided
    on are read here, never taken from the page. A store that cannot write
    raises `OSError`: that is the server failing, not the request.
    """
    if not station_key(station):
        return {"error": "Informe a subestação"}
    if decision is not None and not (isinstance(decision, str)
                                     and decision in (APPROVED, REJECTED)):
        return {"error": "decisão inválida"}
    opened = _open_diff(st, lock, relay_refs, station, decisions)
    if isinstance(opened, str):
        return {"error": opened}
    models, ctx = opened
    rows = model.collect_variables(models, group, only=variable)
    if not rows:
        return {"error": "variável não encontrada"}
    vr = rows[0]
    fr = next((f for f in vr.fields if f.field_name == field), None)
    if fr is None:
        return {"error": "campo não encontrado"}
    if fr.verdict == "EQUAL":
        return {"error": "nada a decidir"}
    if not _decidable(ctx, group, fr):
        return {"error": "esta linha não pode ser decidida"}
    decisions.decide(_field_key(ctx, group, vr.name, fr), _row(fr), decision,
                     station_label=station)
    return {"variable": _var_payload(ctx, group, vr)}
