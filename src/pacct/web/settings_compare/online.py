"""One relay's settings files, read off the device over MMS.

The result is a folder laid out the way `sellib.rdb` extracts a relay --
`Relays/<name>/SET_*.TXT` with `Misc/Cfg.txt` beside them -- so the comparison
takes the device for one more file and needs to know nothing else. Only
FileDirectory, FileOpen, FileRead and FileClose are ever asked of the relay.

Measured on six models of one station, read-only, 2026-12-17. The 411L, 487E-5,
751, 2414 and 2440 list their settings under `/SETTINGS/`, and that listing is
the index used here: `/CFG.TXT` carries the paths on the 4xx only, so it is
asked for the model and nothing more. The SEL-311C-1 serves no settings at all.
A whole relay takes 0.5 s (2414) to 33 s (411L), one file at most 2.5 s.

Three things are about not comparing with something that is not this relay:

- The relay says who it is before any group is read. The IP in an RDB is often
  not the relay's (18 of that station's 30 still had the factory one), and the
  bay next door answers just as well.
- A file in which no setting could be read is a failure and not an empty group,
  which the table would show as every setting missing from the relay. None of
  the 952 files of the local RDBs nor of the 123 read off relays is empty.
- A connection that drops fails the whole reading. Nothing is compared from
  what had arrived.

This module knows nothing of HTTP: the routes are in `handler.py`, which runs
`Reading.run` in a thread and polls `snapshot()`.
"""

from __future__ import annotations

import logging
import re
import secrets
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from py61850.errors import MmsError
from sellib.rdb import relay_meta
from sellib.selogic.catalog import Family, Group, family_from_relaytype
from sellib.settings import parse_settings_file

from pacct.web import mms_files

CFG_PATH = "/CFG.TXT"
SETTINGS_DIR = "/SETTINGS/"

# How long a reading waits for the one it replaced: a silent relay takes the
# client's 10 s to give up on the answer, and as much again on the close.
WAIT_S = 25.0

# Where each family keeps the name the engineer gave the relay. The 24xx call
# it DID; the rest is the settings file every one of them has.
ID_SETTING: dict[Family, tuple[str, str]] = {
    "4xx": ("SET_G1.TXT", "RID"),
    "3xx": ("SET_1.TXT", "RID"),
    "7xx": ("set_1.txt", "RID"),
    "2414": ("set_1.txt", "DID"),
    "2440": ("set_1.txt", "DID"),
}

_ERRORS = {
    "unreachable": ("Sem conexão MMS com {ip}:{port}",
                    "O relé não respondeu. Confira o IP, o cabo e se a porta {port} está liberada."),
    "refused": ("O equipamento em {ip} recusou a conexão MMS",
                "Algo responde na porta {port}, mas não aceita a conexão. "
                "Confira se o IP é mesmo o do relé."),
    "services": ("O relé responde MMS, mas não entrega arquivos",
                 "Os serviços de arquivo MMS parecem desligados: ajuste EMMSFS da porta "
                 "Ethernet. Nada foi lido."),
    "no_settings": ("Este relé não entrega os ajustes por MMS",
                    "Ele responde e lista arquivos, mas nenhum é de ajustes. "
                    "É assim no SEL-311C-1. Nada foi lido."),
    "lost": ("A conexão com o relé caiu durante a leitura",
             "Foram lidos {read} de {total} arquivos. Nada foi comparado."),
    "other": ("O relé não pôde ser lido", "{detail}"),
}


@dataclass(frozen=True)
class Identity:
    """What says which relay this is, in a file and in the device alike."""
    model: str          # "411L"; "" when nothing said it
    family: Family | None
    rid: str


def identity_of(extract_dir: Path, relay_name: str) -> Identity:
    """The identity of `Relays/<relay_name>/`, extracted from a file or read
    off a relay -- one rule for both, or they could never be compared."""
    model = relay_meta(extract_dir, relay_name)[0] or ""
    family = family_from_relaytype(model)
    rid = ""
    if family is not None:
        filename, setting = ID_SETTING[family]
        relay_dir = extract_dir / "Relays" / relay_name
        for path in relay_dir.iterdir():
            if path.name.lower() == filename.lower():
                rid = next((ln.value.strip() for ln in parse_settings_file(path).lines
                            if ln.key.upper() == setting), "")
    return Identity(model, family, rid)


def _same_relay(a: Identity, b: Identity) -> bool:
    """Two blank RIDs prove nothing, so they do not match."""
    return (a.rid.strip() != ""
            and a.rid.strip().casefold() == b.rid.strip().casefold()
            and a.model.casefold() == b.model.casefold())


class _Cancelled(Exception):
    pass


class _Failed(Exception):
    """The reading is over, for a reason in `_ERRORS`."""
    def __init__(self, kind: str, detail: str = ""):
        super().__init__(detail or kind)
        self.kind = kind
        self.detail = detail


class _AnotherRelay(Exception):
    pass


class Reading:
    """One pass over one relay. `run` is called once, on a thread of its own;
    `cancel` and `snapshot` from any other."""

    def __init__(self, *, ip: str, relay_name: str, expected: Identity,
                 groups: Sequence[Group], dest: Path, accept_mismatch: bool = False,
                 logger: logging.Logger | None = None):
        self.id = secrets.token_hex(6)
        self.ip = ip
        # A folder per reading: the comparison caches what it normalised, and
        # reading again has to be seen.
        self.extract_dir = dest / self.id
        self.expected = expected
        self._relay_dir = self.extract_dir / "Relays" / relay_name
        self._relay_name = relay_name
        self._groups = list(groups)
        self._accept_mismatch = accept_mismatch
        self._logger = logger
        self._stop = threading.Event()
        self._ended = threading.Event()         # `run` is over, connection closed
        self._paths: dict[str, str] = {}        # base name, lower case -> relay path
        self._have: set[str] = set()            # base names already on disk
        self._lock = threading.Lock()
        # Everything below is written under the lock and read by `snapshot`.
        self._stage = "connect"
        self._state = "running"
        self._error: dict[str, str] | None = None
        self._found: Identity | None = None
        self._matches = False
        self._can_accept = False
        self._read_at = ""
        self._rows: list[dict[str, Any]] = [
            {"key": g.key, "file": g.file_basename, "label": g.label,
             "state": "wait", "size": None, "note": ""}
            for g in self._groups]

    # -- from the other threads ------------------------------------------------

    def cancel(self) -> None:
        """Over as far as anyone asking is concerned; the thread notices at the
        next chunk and closes the connection."""
        self._stop.set()
        self._finish("cancelled")

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "id": self.id,
                "ip": self.ip,
                "stage": self._stage,
                "state": self._state,
                "error": dict(self._error) if self._error else None,
                "expected": {"model": self.expected.model, "rid": self.expected.rid},
                "found": ({"model": self._found.model, "rid": self._found.rid}
                          if self._found else None),
                "matches": self._matches,
                "can_accept": self._can_accept,
                "rows": [dict(row) for row in self._rows],
                "read": [row["key"] for row in self._rows if row["state"] == "ok"],
                "read_at": self._read_at,
            }

    # -- the reading -----------------------------------------------------------

    def run(self, make_client: Callable[[str, int], Any] = mms_files.default_client,
            after: Sequence[Reading] = ()) -> None:
        """Read it all, once the readings in `after` have let go of the relay.
        Never raises: there is nobody above the thread, and an exception that
        got out would leave the screen on "lendo" for ever."""
        client = None
        try:
            self._wait_for(after)
            self._check()
            client = make_client(self.ip, mms_files.MMS_PORT)
            client.connect()
            with self._lock:
                self._stage = "identify"
            self._read(client)
        except _Cancelled:
            self._finish("cancelled")
        except _AnotherRelay:
            self._finish("mismatch")
        except _Failed as e:
            self._fail(e.kind, e.detail)
        except Exception as e:
            kind = mms_files.failure_kind(e)
            if self._logger is not None:
                self._logger.warning(f"[settings-compare] leitura de {self.ip}: {e}",
                                     exc_info=kind == "other")
            self._fail(kind, str(e))
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass        # the relay may have closed it first
            self._ended.set()

    def _read(self, client) -> None:
        cfg = self._get_if_there(client, CFG_PATH)
        self._list(client)
        self._identify(client, cfg)
        with self._lock:
            self._stage = "files"
        for group, row in zip(self._groups, self._rows, strict=True):
            self._check()
            self._read_group(client, group, row)
        with self._lock:
            states = [row["state"] for row in self._rows]
        if "ok" not in states:
            raise _Failed("other", "O arquivo escolhido não pôde ser lido."
                          if len(states) == 1 else
                          f"Nenhum dos {len(states)} arquivos escolhidos pôde ser lido.")
        with self._lock:
            self._read_at = time.strftime("%H:%M")
        self._finish("incomplete" if "bad" in states else "done")

    def _list(self, client) -> None:
        """Which settings files the relay has, by base name: only the name is
        matched, and what is written here is named by the catalogue."""
        try:
            entries = client.file_directory(SETTINGS_DIR)
        except MmsError as e:
            if not mms_files.is_missing(e):
                raise
            raise _Failed("services" if mms_files.services_off(client)
                          else "no_settings") from e
        sizes: dict[str, int] = {}
        for entry in entries:
            base = re.split(r"[\\/]", entry.name)[-1].lower()
            if base.startswith("set_") and base.endswith(".txt"):
                self._paths[base] = entry.name
                sizes[base] = entry.size
        if not self._paths:
            raise _Failed("no_settings")
        with self._lock:
            for row in self._rows:
                row["size"] = sizes.get(row["file"].lower())

    def _identify(self, client, cfg: bytes | None) -> None:
        if cfg is not None:
            self._store("Misc/Cfg.txt", cfg)
        family = family_from_relaytype(relay_meta(self.extract_dir, self._relay_name)[0]
                                       if cfg is not None else None) or self.expected.family
        if family is not None:
            filename = ID_SETTING[family][0]
            path = self._paths.get(filename.lower())
            data = self._get_if_there(client, path) if path is not None else None
            if data is not None:
                self._store(filename, data)
                self._have.add(filename.lower())
                if cfg is None:
                    # Every settings file opens with the same `[INFO]` block.
                    self._store("Misc/Cfg.txt", data.split(b"\r\n[", 1)[0] + b"\r\n")
        self._relay_dir.mkdir(parents=True, exist_ok=True)
        found = identity_of(self.extract_dir, self._relay_name)
        matches = _same_relay(self.expected, found)
        same_family = found.family is not None and found.family == self.expected.family
        with self._lock:
            self._found = found
            self._matches = matches
            self._can_accept = same_family and not matches
        if not matches and not (self._accept_mismatch and same_family):
            raise _AnotherRelay

    def _read_group(self, client, group: Group, row: dict[str, Any]) -> None:
        base = group.file_basename.lower()
        path = self._paths.get(base)
        if path is None:
            self._row(row, "absent", "o relé não tem este arquivo")
            return
        self._row(row, "run")
        if base not in self._have:
            try:
                data = client.get_file(path, progress=self._on_chunk)
            except MmsError as e:
                self._row(row, "bad", f"o relé recusou: {e}")
                return
            self._store(group.file_basename, data)
        target = self._relay_dir / group.file_basename
        with self._lock:
            row["size"] = target.stat().st_size
        parsed = parse_settings_file(target)
        if not parsed.lines:
            self._row(row, "bad", "formato não reconhecido: nenhum ajuste lido")
        elif n := len(parsed.unread):
            self._row(row, "ok", f"{n} linha não reconhecida" if n == 1
                      else f"{n} linhas não reconhecidas")
        else:
            self._row(row, "ok")

    # -- small parts -----------------------------------------------------------

    def _wait_for(self, others: Sequence[Reading]) -> None:
        """A cancelled reading stops at its next chunk, or when the relay that
        went silent times out. Past that it is not coming back."""
        deadline = time.monotonic() + WAIT_S
        for other in others:
            while not other._ended.wait(0.05) and time.monotonic() < deadline:
                self._check()

    def _get_if_there(self, client, path: str) -> bytes | None:
        try:
            return client.get_file(path, progress=self._on_chunk)
        except MmsError:
            return None

    def _store(self, name: str, data: bytes) -> None:
        """`name` comes from this module or from the catalogue, never from the
        relay."""
        target = self._relay_dir / name
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        except OSError as e:
            # Said apart, because an OSError anywhere else is the connection.
            raise _Failed("other", f"Não foi possível gravar {name}: {e}") from e

    def _check(self) -> None:
        if self._stop.is_set():
            raise _Cancelled

    def _on_chunk(self, _got: int, _size: int) -> None:
        self._check()

    def _row(self, row: dict[str, Any], state: str, note: str = "") -> None:
        with self._lock:
            row["state"] = state
            row["note"] = note

    def _finish(self, state: str) -> None:
        with self._lock:
            if self._state == "running":
                self._state = state

    def _fail(self, kind: str, detail: str = "") -> None:
        title, text = _ERRORS[kind]
        with self._lock:
            if self._state != "running":
                return
            values = {
                "ip": self.ip, "port": mms_files.MMS_PORT, "detail": detail,
                "read": sum(row["state"] == "ok" for row in self._rows),
                "total": len(self._rows)}
            self._error = {"kind": kind, "title": title.format(**values),
                           "text": text.format(**values)}
            self._state = "failed"
