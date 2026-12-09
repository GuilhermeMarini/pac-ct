"""Which MMS address the user picked for a bit that has several.

    cache/mms_address_<ied>.json    {"version": 1, "choices": {BIT: "LD/ITEM"}}

Keyed by the IED's name IN THE SCD, because that is where the candidates come
from: the same `db:RB01` on three attributes of `QCD1_TFE_UPC1`. Not by the
RDB's relay name (the notes' key) -- the two files are written by different
tools and spell a bay differently, and a choice is about an address of the
SCD's IED, not about a drawing.

The registry is the PROCESS's, like the notes': two diagrams on one relay
share one link and one transport, and two visitors reading the same relay
must not overwrite each other's file from two stale copies.

A choice is only ever a preference. `mms_map.resolve_map` honours it when it
still names one of the bit's served candidates and ignores it otherwise, so a
file left behind by another SCD revision costs nothing.
"""

from __future__ import annotations

import json
import re
import threading

from pacct.paths import CACHE_DIR, atomic_write_text

_lock = threading.Lock()


def _key(ied_name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", ied_name or "") or "unknown"


def _path(ied_name: str):
    return CACHE_DIR / f"mms_address_{_key(ied_name)}.json"


def load(ied_name: str | None) -> dict[str, str]:
    """`BIT -> ref` for this IED, or `{}`. Never raises: a broken file is the
    same as no file, and the default address is then read."""
    if not ied_name:
        return {}
    p = _path(ied_name)
    with _lock:
        if not p.is_file():
            return {}
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
    raw = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return {}
    return {str(k).upper(): str(v) for k, v in raw.items()
            if isinstance(v, str) and v}


def save(ied_name: str | None, choices: dict[str, str]) -> None:
    """Writes the whole set, atomically. An empty set removes the file."""
    if not ied_name:
        return
    p = _path(ied_name)
    with _lock:
        if not choices:
            p.unlink(missing_ok=True)
            return
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(p, json.dumps(
            {"version": 1, "choices": dict(sorted(choices.items()))},
            ensure_ascii=False, indent=1))
