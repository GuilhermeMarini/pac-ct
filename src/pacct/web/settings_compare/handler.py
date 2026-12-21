"""Routes for the Comparador de Ajustes.

Absolute routes, like every other tool: `mount.py`'s single dispatcher strips
the `/settings-compare` prefix before delegating, and the shim rewrites the
client's `fetch` calls.

Ten routes and no export: the tool answers questions about RDBs that are
already in the project library and adds no file to it. Four of them, under
`/online/`, put a relay read over MMS in the place of a second file; what they
read stays in the session's own folder and goes away with it. The comparison
lives in `model.py`, the per-visitor state in `state.py`, what reviewers
decided about a difference in `decisions.py` (shared by every visitor, so it is
the one thing here that is not per session), the reading in
`online.py` and the address it is offered in `target.py`; what is left here is
reading the chosen files out of the library, reporting progress, and turning a
dict into JSON.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import threading
from collections.abc import Iterator
from dataclasses import asdict
from urllib.parse import parse_qs, urlparse

from py61850.scl import SclDocument
from sellib.rdb import short_sha as _short_sha
from sellib.selogic.catalog import groups_for_family

from pacct import library as filelib
from pacct.web import mms_files
from pacct.web.session import SessionHandler
from pacct.web.settings_compare import load_template, online, state, target
from pacct.web.settings_compare.decisions import DecisionStore, default_store

INDEX_HTML = load_template("index.html")

# What this tool reads: a QuickSet RDB and a SEL Grid GRX, which `sellib.grx`
# extracts into the RDB's own layout -- `normalize_relay` cannot tell them
# apart. One value, used by the listing (`/state`) AND by key resolution
# (`_ensure_rdbs`): if the two disagreed, a GRX would show up on screen and
# answer "rele nao encontrado" once chosen. It is the same string the page's
# picker sends as `?kind=`.
SOURCE_KINDS = f"{filelib.KIND_RDB},{filelib.KIND_GRX}"

# The numbered navigation is the same on the nine screens -- lives in theme.py.


def build_settings_compare_handler(logger: logging.Logger, sessions,
                                   make_client=mms_files.default_client,
                                   decisions: DecisionStore | None = None) -> type:
    """Return the Settings Compare handler class. `make_client(ip, port)` opens
    the connection a relay is read through, and `decisions` is the store the
    reviewers' approvals and rejections are kept in (the process-wide one when
    None); both are there for the tests.

    Opens no server: serving is done by the single dispatcher of
    `pacct.web.mount`, which mounts this handler at `/settings-compare/`.
    State and uploads are per session (`self.sess()` / `self.sdir()`), not
    per process -- cleanup included: the session's whole directory goes away
    when it expires.
    """

    store = decisions if decisions is not None else default_store()

    class Handler(SessionHandler):
        session_key = "settings-compare"
        state_factory = state.SettingsCompareState
        server_sessions = sessions

        def _read_json(self) -> dict | None:
            """The request's JSON, under `MAX_JSON_BODY`.

            `None` means malformed; `{}` means empty. The ceiling comes from
            `SessionHandler.read_body` -- this used to allocate whatever the
            client's `Content-Length` claimed.
            """
            raw = self.read_body()
            if not raw:
                return {}
            try:
                return json.loads(raw)
            except (json.JSONDecodeError, ValueError):
                return None

        def _ensure_rdbs(self, keys) -> None:
            """Ensure every short key is in `st.rdbs`.

            A safety net on the same principle as `/state`: the RDB is in
            the visitor's library, so no route has to demand that the page
            "adopted" it first. Without this, a tab left open while the
            session lost its state would answer "rele nao encontrado" for a
            file that is right there.
            """
            st = self.sess()
            for key in keys:
                with self.require_session().lock:
                    if key in st.rdbs:
                        continue
                entry = self.library_entry(key, SOURCE_KINDS)
                if entry is not None and entry.rdb is not None:
                    with self.require_session().lock:
                        st.rdbs[_short_sha(entry.rdb.sha256)] = entry.rdb

        # -- a relay read online --------------------------------------------

        def _file_relay(self, body: dict):
            """The relay of the file `{rdb_key, relay_name}` names, or None."""
            key = body.get("rdb_key")
            if isinstance(key, str):
                self._ensure_rdbs({key})
            return state.file_relay(self.sess(), self.require_session().lock,
                                    key, body.get("relay_name"))

        def _scd_addresses(self) -> Iterator[dict[str, tuple[str, ...]]]:
            """The addresses in each SCD of the project, newest first, each
            parsed when it is reached and only once."""
            st = self.sess()
            lock = self.require_session().lock
            lib = filelib.library_for(sessions, self.require_session())
            with lock:
                entries = lib.list(filelib.KIND_SCD)
            for entry in reversed(entries):
                with lock:
                    known = st.scd_ips.get(entry.sha256)
                if known is None:
                    try:
                        known = target.scd_addresses(SclDocument.load(entry.scd_path))
                    except Exception as e:
                        logger.warning(f"[settings-compare] SCD {entry.display_name} "
                                       f"não pôde ser lido: {e}")
                        known = {}
                    with lock:
                        st.scd_ips[entry.sha256] = known
                yield known

        def _online_target(self, body: dict) -> None:
            found = self._file_relay(body)
            if found is None:
                self._send_json(400, {"error": "IED não encontrado"})
                return
            info, relay = found
            self._send_json(200, asdict(target.choose(
                relay.name, relay.ip or "", self._scd_addresses(),
                target.emmsfs_of(info.extract_dir / "Relays" / relay.name))))

        def _online_start(self, body: dict) -> None:
            found = self._file_relay(body)
            expected = (online.identity_of(found[0].extract_dir, found[1].name)
                        if found is not None else None)
            if found is None or expected is None or expected.family is None:
                self._send_json(400, {"error": "IED não encontrado"})
                return
            try:
                ip = str(ipaddress.IPv4Address(str(body.get("ip")).strip()))
            except ValueError:
                self._send_json(400, {"error": "IP inválido"})
                return
            keys = body.get("groups")
            groups = [g for g in groups_for_family(expected.family)
                      if isinstance(keys, list) and g.key in keys]
            if not groups:
                self._send_json(400, {"error": "Escolha pelo menos um grupo"})
                return
            reading = online.Reading(
                ip=ip, relay_name=found[1].name, expected=expected, groups=groups,
                dest=self.sdir("online"), logger=logger,
                accept_mismatch=body.get("accept_mismatch") is True)
            replaced = state.start_reading(self.sess(), self.require_session().lock, reading)
            threading.Thread(target=reading.run, args=(make_client, replaced), daemon=True,
                             name=f"settings-online-{reading.id}").start()
            logger.info(f"[settings-compare] lendo {found[1].name} em {ip}: "
                        f"{len(groups)} grupo(s)")
            self._send_json(202, {"id": reading.id})

        def _online_status(self, reading_id: object, cancel: bool = False) -> None:
            st, lock = self.sess(), self.require_session().lock
            with lock:
                reading = (st.readings.get(reading_id)
                           if isinstance(reading_id, str) else None)
            if reading is None:
                self._send_json(404, {"error": "Leitura não encontrada"})
                return
            if cancel:
                reading.cancel()
            self._send_json(200, state.reading_status(st, lock, reading))

        def _decision(self) -> None:
            """Record (or clear) a reviewer's decision on one field.

            `state.decide` assumes strings and dicts of strings, so what is
            not is refused here, before it can raise.
            """
            body = self._read_json()
            if not isinstance(body, dict):
                self._send_json(400, {"error": "JSON invalido"})
                return
            if "decision" not in body:
                self._send_json(400, {"error": "decisão ausente"})
                return
            refs = body.get("relays")
            if (not isinstance(refs, list) or not refs
                    or not all(isinstance(r, dict)
                               and isinstance(r.get("rdb_key"), str)
                               and isinstance(r.get("relay_name"), str)
                               for r in refs)):
                self._send_json(400, {"error": "Informe os relés comparados"})
                return
            group, variable, field = (body.get(k) for k in ("group", "variable", "field"))
            if not (isinstance(group, str) and isinstance(variable, str)
                    and isinstance(field, str)):
                self._send_json(400, {"error": "Informe o grupo, a variável e o campo"})
                return
            station = body.get("station")
            self._ensure_rdbs({r["rdb_key"] for r in refs})
            try:
                out = state.decide(
                    self.sess(), self.require_session().lock, store,
                    station=station if isinstance(station, str) else "",
                    relay_refs=refs, group=group, variable=variable, field=field,
                    decision=body["decision"])
            except OSError as e:
                logger.exception("[settings-compare] erro gravando decisão")
                self._send_json(500, {"error": f"Não foi possível gravar a decisão: {e}"})
                return
            except Exception as e:
                # As `/diff` does: an answer, rather than a dropped connection.
                logger.exception("[settings-compare] erro decidindo")
                self._send_json(500, {"error": f"erro interno: {e}"})
                return
            self._send_json(400 if "error" in out else 200, out)

        def do_GET(self):
            url = urlparse(self.path)
            path = url.path
            if path in ("/", "/index.html"):
                self._send(200, INDEX_HTML, "text/html; charset=utf-8")
                return
            if path == "/settings-state":
                # Sentinel the home uses to detect that this tool is up.
                self._send_json(200, {"ok": True})
                return
            if path == "/state":
                # The PROJECT's library, not "the RDBs this tool has
                # adopted". There used to be two lists on screen -- the
                # project's files in a selector and the adopted ones in a
                # list beside it -- and a "Usar" button that only copied a
                # pointer from one to the other. It was the leftover of when
                # the comparator had an upload of its own. Listing also
                # registers into `st.rdbs`, which is what makes choosing a
                # file a single click: `/groups` and `/diff` still find the
                # RDB by its short key with no step at all.
                st = self.sess()
                lib = filelib.library_for(sessions, self.require_session())
                with self.require_session().lock:
                    entries = [e for e in lib.list(SOURCE_KINDS)
                               if e.rdb is not None]
                    for e in entries:
                        st.rdbs[_short_sha(e.require_rdb().sha256)] = e.require_rdb()
                # Outside the lock: a summary walks the extraction's
                # `Relays/` and reads two small files per relay (6.6 ms for 46
                # relays), and nothing in it touches session state.
                rdbs = [state.rdb_summary(_short_sha(e.require_rdb().sha256),
                                          e.require_rdb(), e.kind)
                        for e in entries]
                rdbs.reverse()
                self._send_json(200, {"rdbs": rdbs, "stations": store.stations()})
                return
            if path == "/online/status":
                self._online_status(parse_qs(url.query).get("id", [""])[0])
                return
            self._send(404, "not found", "text/plain")

        def do_POST(self):
            path = urlparse(self.path).path

            if path == "/online/target":
                self._online_target(self._read_json_body())
                return
            if path == "/online/start":
                self._online_start(self._read_json_body())
                return
            if path == "/online/cancel":
                self._online_status(self._read_json_body().get("id"), cancel=True)
                return

            if path == "/groups":
                body = self._read_json()
                if body is None:
                    self._send_json(400, {"error": "JSON invalido"})
                    return
                refs = body.get("relays") or []
                pairs = [(r["rdb_key"], r["relay_name"]) for r in refs]
                self._ensure_rdbs({k for k, _ in pairs})
                fam, groups = state.list_groups_for_relays(self.sess(), self.require_session().lock, pairs)
                if fam is None:
                    self._send_json(400, {"error": "familia inconsistente ou rele invalido"})
                    return
                self._send_json(200, {"family": fam, "groups": groups})
                return

            if path == "/diff":
                job = self.job()
                job.stage("Lendo ajustes dos reles", 10)
                body = self._read_json()
                if body is None:
                    self._send_json(400, {"error": "JSON invalido"})
                    return
                refs = body.get("relays") or []
                group_keys = body.get("groups") or []
                station = body.get("station")
                self._ensure_rdbs({r.get("rdb_key") for r in refs
                                   if r.get("rdb_key")})
                try:
                    payload = state.compute_diff_payload(
                        self.sess(), self.require_session().lock, refs, group_keys,
                        on_progress=lambda d, t, st: job.fraction(st, d, t),
                        decisions=store,
                        station=station if isinstance(station, str) else "",
                    )
                except Exception as e:
                    logger.exception("[settings-compare] erro computando diff")
                    job.fail(str(e))
                    self._send_json(500, {"error": f"erro interno: {e}"})
                    return
                if "error" in payload:
                    job.fail(payload["error"])
                    self._send_json(400, payload)
                    return
                job.finish("Diff pronto")
                self._send_json(200, payload)
                return

            if path == "/decision":
                self._decision()
                return

            self._send(404, "not found", "text/plain")

    return Handler
