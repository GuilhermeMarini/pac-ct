"""The GLV routes.

One page only (`/glv/`), with a tab strip: one diagram per tab, each with its
own relay. Switching tabs does not reload -- the client fetches `/meta?d=` and
re-renders the page strip and the viewer.

The list of diagrams belongs to the visitor's SESSION (cookie `selsid`), like
the other four tools. The connection to the relay does not: it belongs to the
process and is refcounted (see `link.py`), because there is only one relay and
it accepts few simultaneous sessions.

There is no more `GlvMount.active` and no session thread blocked on an Event:
the GLE selector became the page `/novo`, and connecting became
`POST /connect?d=`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import parse_qs, quote, urlparse

from sellib.models import relay_models
from sellib.rdb import find_gle, relays_to_dict

from pacct import library as filelib
from pacct.paths import resolve_gle_path
from pacct.web.glv import events, load_template, scd_ieds
from pacct.web.glv.diagram import build_diagram
from pacct.web.glv.link import LinkPool
from pacct.web.glv.notes import NOTE_MAX_BYTES
from pacct.web.glv.ser import SerRegistry
from pacct.web.glv.transport import DEFAULT_PORTS, SCAN_MMS
from pacct.web.session import SessionHandler

DASHBOARD_HTML = load_template("dashboard.html")
# The `<!--NAV:glv-->` inside `.shell` is resolved per request in
# `mount.py:_resolve_markup()`, with the visitor's theme in hand. Do not
# substitute it here: the three directions do not share the nav markup.
LANDING_HTML = load_template("landing.html")

_IP_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")


def _valid_ipv4(s: str) -> bool:
    if not _IP_RE.match(s):
        return False
    return all(0 <= int(p) <= 255 for p in s.split("."))


@dataclass(frozen=True)
class GlvDefaults:
    """Default values read from config.ini ONCE, at boot.

    `setup_relay` used to read the cfg directly and the selection screen wrote
    into it -- with two diagrams, opening the second rewrote the first's IP.
    """

    ip: str = ""
    port: int = 23
    acc_password: str = "OTTER"
    poll_interval: float = 0.5
    relay_name: str = "(relé)"
    gle_file: str | None = None    # --gle: semeia um diagrama na sessao nova
    no_relay: bool = False           # --no-relay: sem botao Conectar
    max_links: int = 4
    max_diagrams: int = 8
    setup_timeout: float = 60.0      # caps login+autoconfig, not discovery
    mms_interval_ms: int = 100       # periodo inicial do modo MMS
    scan_mode: str = "telnet"        # padrao da tela de selecao


class _GlvSession:
    """The diagrams a visitor has open."""

    def __init__(self):
        self.diagrams: dict = {}
        self.order: list = []
        self.active: str | None = None
        self.counter: int = 0
        self.rdb = None              # the picker's most recent RDB
        # `{sha256 of the SCD: its IEDs}`. The selection screen asks on every
        # edit of an IP, and reading a real SCD costs 0.6 to 1.2 s. Keyed by
        # content, so an entry can never go stale.
        self.scd_ieds: dict[str, tuple[scd_ieds.ScdIed, ...]] = {}


def build_glv_handler(logger, sessions, defaults: GlvDefaults,
                      ser_registry: SerRegistry | None = None) -> type:
    """Return the GLV handler class, mounted at `/glv/` by the dispatcher.

    `ser_registry` is only ever passed by a test, to read the SER from a fake
    relay; the application builds its own.
    """

    pool = LinkPool(logger, max_links=defaults.max_links)
    # Process-wide, like the pool: the SER is the relay's, not the visitor's.
    ser_logs = ser_registry or SerRegistry(logger)

    def _new_session():
        st = _GlvSession()
        if defaults.gle_file:
            # `--gle`: opens that file directly, skipping the selector.
            path = resolve_gle_path(defaults.gle_file)
            if path.is_file():
                _open_diagram(st, path, defaults.relay_name, path.stem,
                              defaults.ip, defaults.port, None)
            else:
                logger.error("Arquivo GLE nao encontrado: %s -- abrindo o "
                             "seletor.", path)
        return st

    def _open_diagram(st, gle_path, relay_name, gle_name, ip, port, relay_model,
                      scan_mode=defaults.scan_mode, scd_sha=None, scd_path=None,
                      scd_name="", scd_ied=""):
        st.counter += 1
        did = f"d{st.counter}"
        d = build_diagram(did, gle_path, relay_name, gle_name, ip, port,
                          relay_model, logger, scan_mode=scan_mode,
                          scd_sha=scd_sha, scd_path=scd_path,
                          scd_name=scd_name, scd_ied=scd_ied)
        st.diagrams[did] = d
        st.order.append(did)
        st.active = did
        return d

    def _close_session(sess):
        """Session expired: drop the connections before the dir rmtree."""
        st = sess.data.get("glv")
        if st is None:
            return
        for d in list(st.diagrams.values()):
            d.close(pool)
        st.diagrams.clear()
        st.order.clear()
        st.active = None

    sessions.on_expire = _close_session

    class Handler(SessionHandler):
        session_key = "glv"
        state_factory = staticmethod(_new_session)
        server_sessions = sessions

        # -- helpers --------------------------------------------------------

        def _diagram(self, qs):
            """Diagrama de `?d=<id>`, ou o ativo. None -> ja respondeu 404."""
            st = self.sess()
            did = (qs.get("d") or [""])[0] or st.active
            d = st.diagrams.get(did) if did else None
            if d is None:
                self._send_json(404, {"error": "diagrama não encontrado"})
                return None, None
            return st, d

        def _tabs_payload(self, st) -> dict:
            return {
                "diagrams": [st.diagrams[i].tab(defaults) for i in st.order
                             if i in st.diagrams],
                "active": st.active,
                "max_diagrams": defaults.max_diagrams,
                "max_links": defaults.max_links,
                "no_relay": defaults.no_relay,
                "links": pool.snapshot(),
            }

        def _body(self):
            """The request body and its length, under `MAX_JSON_BODY`.

            Every GLV POST comes through here and none of them is large: the
            biggest is a notepad's HTML, itself capped at `NOTE_MAX_BYTES`.
            The ceiling was missing entirely, so `/note` read whatever the
            client declared and only THEN compared the length against its own
            limit. `/values` is a GET and never reaches this.
            """
            body = self.read_body()
            return body, len(body)

        def _landing_state(self) -> dict:
            st = self.sess()
            info = st.rdb
            base = {
                "no_relay_default": defaults.no_relay,
                "no_relay_locked": defaults.no_relay,
                "open_diagrams": len(st.diagrams),
                # Default for every row of the selection screen. The landing
                # hardcoded 'telnet' in the HTML and always sent an explicit
                # mode in the POST, so `[web] glv_scan_mode` was only a
                # fallback for a client that said nothing -- and this client
                # always says. Setting `mms` in config.ini changed nothing on
                # the screen.
                "scan_mode": defaults.scan_mode,
                "max_diagrams": defaults.max_diagrams,
            }
            if info is None:
                base["has_rdb"] = False
                return base
            base.update({
                "has_rdb": True,
                "rdb_name": info.display_name,
                "sha256": info.sha256,
                "reused": info.reused,
                "relays": relays_to_dict(info.relays),
            })
            return base

        # -- GET ------------------------------------------------------------

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path in ("/", "/index.html"):
                st = self.sess()
                if not st.order:
                    # A shell with no tabs at all has nothing to show.
                    self._redirect(f"{self.mount_prefix}/novo")
                    return
                did = (qs.get("d") or [""])[0]
                if did in st.diagrams:
                    st.active = did
                # `${PAGE_DATA}` and not `${BOOT_JSON}`: the script that reads
                # it is `web/static/js/glv/dashboard.js` now, and a `.js` takes
                # no substitution -- the payload travels in the page's
                # `<script type="application/json" id="page-data">` block and
                # is read with `PacPage.data()`, same as `/files/`. Keyed under
                # `boot` so a second thing the server wants to hand down needs
                # no second mechanism. Substituted per REQUEST, unlike the
                # `/files/` one: this is the visitor's open tabs.
                html = DASHBOARD_HTML.replace(
                    "${PAGE_DATA}",
                    json.dumps({"boot": self._tabs_payload(st)},
                               ensure_ascii=False))
                self._send(200, html, "text/html; charset=utf-8")
                return

            if path == "/novo":
                self._send(200, LANDING_HTML, "text/html; charset=utf-8")
                return

            if path == "/landing-state":
                self._send_json(200, self._landing_state())
                return

            if path == "/diagrams":
                self._send_json(200, self._tabs_payload(self.sess()))
                return

            if path == "/meta":
                st, d = self._diagram(qs)
                if d is None:
                    return
                self._send_json(200, d.meta(defaults))
                return

            if path == "/values":
                st, d = self._diagram(qs)
                if d is None:
                    return
                page = (qs.get("page") or [""])[0]
                self._send(200, json.dumps(d.values(page)), "application/json")
                return

            if path == "/events":
                st, d = self._diagram(qs)
                if d is None:
                    return
                self._stream_events(d, (qs.get("page") or [""])[0])
                return

            if path.startswith("/pages/"):
                st, d = self._diagram(qs)
                if d is None:
                    return
                safe_id = path[len("/pages/"):]
                svg = d.svgs.get(safe_id)
                if svg is None:
                    self._send(404, "not found", "text/plain")
                else:
                    # This is where we learn which page the visitor opened:
                    # this GET is the only path to the SVG, and both the page
                    # strip click and the variable search's navigation go
                    # through it. See `GlvDiagram.remember_page`.
                    d.remember_page(safe_id)
                    if (qs.get("have") or [""])[0]:
                        # The client already has this page's SVG parsed and
                        # only came to say which page it opened -- so the
                        # invariant above still holds and ~48 kB stays home.
                        self.send_response(204)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    else:
                        self._send(200, svg, "image/svg+xml")
                return

            if path == "/group-state":
                st, d = self._diagram(qs)
                if d is None:
                    return
                self._send_json(200, d.notes.group_payload())
                return

            if path == "/note":
                st, d = self._diagram(qs)
                if d is None:
                    return
                self._send_json(200, d.notes.note_payload())
                return

            if path == "/highlights":
                st, d = self._diagram(qs)
                if d is None:
                    return
                self._send_json(200, d.notes.highlight_payload())
                return

            if path == "/vb-source":
                st, d = self._diagram(qs)
                if d is None:
                    return
                self._send_json(200, self._vb_source_payload(d))
                return

            if path == "/addresses":
                st, d = self._diagram(qs)
                if d is None:
                    return
                page = (qs.get("page") or [""])[0]
                self._send_json(200, d.address_choices(page))
                return

            if path == "/unreachable":
                st, d = self._diagram(qs)
                if d is None:
                    return
                self._send_json(200, d.unreachable())
                return

            if path == "/unreachable.txt":
                st, d = self._diagram(qs)
                if d is None:
                    return
                self._send_unreachable_txt(d)
                return

            if path == "/debug/analogs":
                st, d = self._diagram(qs)
                if d is None:
                    return
                self._send(200, json.dumps(d.debug_analogs(), default=str),
                           "application/json")
                return

            self._send(404, "not found", "text/plain")

        def _send_unreachable_txt(self, d) -> None:
            """The same list as a file, to be pasted into the IED model's
            editor. Three hundred names do not copy off the screen, and the
            header commented with `#` says which relay and which drawing they
            came from without becoming a name by accident."""
            out = d.unreachable()
            head = [
                f"# GLV — variáveis fora do alcance da leitura {out['scan_mode']}",
                f"# relé: {d.relay_name}   desenho: {d.gle_name}",
                f"# {out['count']} de {out['total']} variáveis do desenho",
                f"# gerado em {datetime.now():%Y-%m-%d %H:%M}",
            ]
            if not out["available"]:
                head.append("# (diagrama desconectado — lista indisponível)")
            body = ("\n".join(head + list(out["names"])) + "\n").encode("utf-8")
            name = f"{d.relay_name}_{d.gle_name}_fora_do_modelo.txt"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            # RFC 5987: relay names have accents (see `web/files/handler`).
            self.send_header("Content-Disposition",
                             "attachment; filename*=UTF-8''"
                             + quote(name, safe=""))
            self.end_headers()
            self.wfile.write(body)

        def _redirect(self, location: str):
            self.send_response(302)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _stream_events(self, d, page: str) -> None:
            """Hold the connection open and write what `event_frames` yields.

            This is the whole of the transport change. The screen used to ask
            every 100-500 ms for values that had not moved; now one connection
            per open tab stays up and a frame goes out when the relay says
            something -- so the latency is the round trip (1 ms on loopback)
            instead of the wait for the next turn of a clock.

            No `Content-Length`: the body ends when the connection does, and
            `Connection: close` says so. A dead tab surfaces as a write that
            raises, which is how a stream normally ends -- not an error.
            """
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            # Named because a reverse proxy that buffers turns a push back into
            # a poll with extra steps. Nothing in front of this server today,
            # but the header costs nothing and the failure it prevents is a
            # screen that updates in bursts for no visible reason.
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            try:
                for frame in events.event_frames(d, page):
                    self.wfile.write(frame.encode("utf-8"))
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            except OSError as e:                 # pragma: no cover - socket
                logger.debug("[glv] stream %s encerrado: %s", d.id, e)

        # -- POST -----------------------------------------------------------

        def do_POST(self):
            parsed = urlparse(self.path)
            route = parsed.path
            qs = parse_qs(parsed.query)

            if route == "/select-rdb":
                self._select_rdb()
                return
            if route == "/match-ieds":
                self._match_ieds()
                return
            if route == "/diagrams":
                self._create_diagram()
                return
            if route == "/diagrams/batch":
                self._create_diagrams_batch()
                return
            if route == "/diagrams/close":
                st, d = self._diagram(qs)
                if d is None:
                    return
                d.close(pool)
                st.diagrams.pop(d.id, None)
                if d.id in st.order:
                    st.order.remove(d.id)
                if st.active == d.id:
                    st.active = st.order[-1] if st.order else None
                self._send_json(200, self._tabs_payload(st))
                return
            if route == "/diagrams/activate":
                st, d = self._diagram(qs)
                if d is None:
                    return
                st.active = d.id
                self._send_json(200, {"active": st.active})
                return
            if route == "/connect":
                st, d = self._diagram(qs)
                if d is None:
                    return
                if defaults.no_relay:
                    self._send_json(409, {
                        "error": "modo visualização (--no-relay): conexão "
                                 "desabilitada nesta execução"})
                    return
                job_id = d.connect_async(pool, defaults)
                self._send_json(202, {"job": job_id, "diagram": d.id})
                return
            if route == "/disconnect":
                st, d = self._diagram(qs)
                if d is None:
                    return
                d.disconnect(pool)
                self._send_json(200, d.tab(defaults))
                return
            if route == "/period":
                st, d = self._diagram(qs)
                if d is None:
                    return
                body, _ = self._body()
                try:
                    ms = int(json.loads(body or b"{}").get("interval_ms"))
                except (TypeError, ValueError, AttributeError,
                        json.JSONDecodeError):
                    self._send_json(400, {"error": "intervalo inválido"})
                    return
                self._send_json(200, d.set_interval_ms(ms))
                return
            if route == "/addresses":
                st, d = self._diagram(qs)
                if d is None:
                    return
                body, _ = self._body()
                try:
                    data = json.loads(body or b"{}")
                    bit = str(data.get("bit") or "")
                    ref = data.get("ref") or None
                except (AttributeError, json.JSONDecodeError):
                    self._send_json(400, {"error": "corpo inválido"})
                    return
                if not bit or (ref is not None and not isinstance(ref, str)):
                    self._send_json(400, {"error": "informe bit e ref"})
                    return
                if not d.choose_address(bit, ref):
                    # Disconnected, telnet, or a `ref` that is not one of
                    # this bit's served addresses: the map is unchanged, and
                    # saying 409 rather than 400 because the same request
                    # would succeed against the state the screen thinks it
                    # is showing.
                    self._send_json(409, {
                        "error": f"{bit}: endereço não está entre os que "
                                 f"este relé serve para o bit"})
                    return
                page = (qs.get("page") or [""])[0]
                self._send_json(200, d.address_choices(page))
                return
            if route in ("/group-state", "/note", "/highlights"):
                self._notes_post(route, qs)
                return
            if route == "/ser":
                self._ser(qs)
                return

            self._send(404, "not found", "text/plain")

        def _ser(self, qs) -> None:
            """Read the relay's SER (see `ser.py`) and answer what came after
            `?after=`. A POST because it talks to the relay every time it is
            called -- a GET that does that would be a lie a cache could act on.

            It needs the diagram for one thing, the relay's IP, and reads over
            its own MMS connection: connected or not, telnet or MMS, the
            diagram's link is never touched.
            """
            st, d = self._diagram(qs)
            if d is None:
                return
            if defaults.no_relay:
                self._send_json(409, {
                    "error": "modo visualização (--no-relay): leitura do relé "
                             "desabilitada nesta execução"})
                return
            if not d.ip:
                self._send_json(409, {"error": "o diagrama não tem IP do relé"})
                return
            try:
                after = int((qs.get("after") or ["0"])[0] or 0)
            except ValueError:
                self._send_json(400, {"error": "after inválido"})
                return
            log = ser_logs.log_for(d.ip)
            log.refresh()
            if log.error:
                # 502: the request was fine, the relay behind it was not.
                self._send_json(502, {"error": log.error})
                return
            self._send_json(200, {"relay": d.relay_name, **log.payload(after)})

        # -- escolha do RDB e criacao ---------------------------------------

        def _select_rdb(self):
            """The body of the old /rdb-upload, from `process_upload` on.

            The file already entered the project at `/files/` and has already
            been extracted once; here we only point at it.
            """
            body, _ = self._body()
            try:
                payload = json.loads(body or b"{}")
            except (json.JSONDecodeError, ValueError):
                payload = {}
            sha = str(payload.get("sha256") or "").strip()
            lib = filelib.library_for(sessions, self.require_session())
            with self.require_session().lock:
                entry = lib.get(sha)
            if entry is None or entry.kind != filelib.KIND_RDB:
                self._send_json(404, {
                    "error": "Arquivo nao esta mais no projeto."})
                return
            info = entry.require_rdb()
            self.sess().rdb = info
            logger.info("[glv] RDB '%s' (%s) escolhido; %d rele(s) com GLE",
                        info.display_name, info.sha256[:16], len(info.relays))
            self._send_json(200, self._landing_state())

        def _resolve_scd(self, scd_sha: str | None):
            """`(path, shown name)` of the SCD chosen for this diagram, from
            the same library as `/files/`. Resolved HERE, in the request,
            because this handler is the only place with the session
            (`self.session`) in hand -- the diagram is built without touching
            the network and connects in a thread of its own that has only what
            this method stored on it.

            Absence (empty sha, file left the project, or not an SCD) is not
            an error: the MMS transport still has the factory table as a
            second source, and a diagram without an SCD is a valid case, just
            less covered -- it simply has no VB source to show.

            The name travels beside the path because the library stores an SCD
            as `<sha12>.scd`: the panel has to say `subestacao.scd`, not a
            hash. Same trap `st.scd_name` exists for in the VB Updater.
            """
            if not scd_sha:
                return None, ""
            lib = filelib.library_for(sessions, self.require_session())
            with self.require_session().lock:
                entry = lib.get(scd_sha)
            if entry is None or entry.kind != filelib.KIND_SCD:
                logger.warning(
                    "[glv] SCD %s não está mais no projeto; MMS segue só com "
                    "a tabela de fábrica.", scd_sha[:16])
                return None, ""
            return entry.scd_path, entry.display_name

        def _scd_ieds(self, scd_sha: str, scd_path):
            """The IEDs of an SCD of this project, read once per session.
            `None` when the file cannot be read -- which is not kept, so that
            asking again reads it again."""
            known = self.sess().scd_ieds
            if scd_sha not in known:
                ieds = scd_ieds.read(scd_path)
                if ieds is None:
                    return None
                known[scd_sha] = ieds
            return known[scd_sha]

        def _match_ieds(self):
            """The SCD's IEDs, and which one each relay on the screen is.

            The screen sends the relays with the IP typed on each row, and not
            just the sha, because the address is what the match goes by and it
            is editable there. Answering both at once is what keeps the rule
            in Python: the browser only shows what came back.
            """
            payload = self._read_json_body()
            raw = payload.get("relays")
            try:
                if not isinstance(raw, list):
                    raise TypeError("relays")
                relays = [(str(r["relay"]), str(r.get("ip") or "").strip())
                          for r in raw]
            except (KeyError, TypeError, AttributeError):
                self._send_json(400, {"error": "bad request"})
                return
            sha = str(payload.get("scd_sha") or "").strip()
            scd_path, scd_name = self._resolve_scd(sha)
            if scd_path is None:
                self._send_json(404, {
                    "error": "Arquivo não está mais no projeto."})
                return
            job = self.job()
            job.stage("Lendo os IEDs do SCD", 10)
            ieds = self._scd_ieds(sha, scd_path)
            if ieds is None:
                job.fail("SCD ilegível")
                self._send_json(422, {"error": f"SCD ilegível: {scd_name}"})
                return
            matches = {}
            for relay, ip in relays:
                ied, by = scd_ieds.match(ieds, relay_name=relay, ip=ip)
                if ied:
                    matches[relay] = {"ied": ied, "by": by}
            job.finish(f"{len(ieds)} IED(s)")
            self._send_json(200, {"ieds": [i.to_dict() for i in ieds],
                                  "matches": matches})

        def _resolve_ied(self, scd_sha: str | None, relay: str, ied: str):
            """`(IED, None)` to open the diagram with, or `(None, (status,
            msg))`.

            `""` when nothing was selected, and when the SCD it was selected
            from left the project: the diagram then opens without an SCD, as
            it always did, and there is nothing left to look the IED up in.
            """
            if not ied or not scd_sha:
                return "", None
            scd_path, scd_name = self._resolve_scd(scd_sha)
            if scd_path is None:
                return "", None
            ieds = self._scd_ieds(scd_sha, scd_path)
            if ieds is not None and all(i.name != ied for i in ieds):
                return None, (400, f"o IED {ied!r} escolhido para {relay} não "
                                   f"está no SCD {scd_name}")
            return ied, None

        def _vb_source_payload(self, d) -> dict:
            """What the VB-source layer draws with.

            The WHOLE map in one trip -- 256 entries at most, a few kB -- and
            not per page: the layer is re-applied on every page switch, and a
            request per switch would put a 22 MB parse behind a click that
            today is a cached SVG. `GlvDiagram.vb_sources` reads once per
            diagram and keeps it.

            The same answer serves a live diagram and a dead one: what the
            connection changes is only how the browser DRAWS the map (live,
            the block fill belongs to the bit state, so only the signature
            and the hover card come out), and the browser already knows that
            from the tab strip it polls anyway.
            """
            base = {"scd": d.scd_name}
            m = d.vb_sources()
            if m is None:
                return {**base, "sources": {}, "census": {},
                        "error": "nenhum SCD foi escolhido para este diagrama"}
            return {**base, **m.to_dict()}

        def _resolve_gle(self, st, relay: str, gle: str, ip_raw: str):
            """Validate a (relay, GLE) pair + IP and resolve the relay model.

            Returns `((path, model, ip), None)` or `(None, (status, msg))`.
            It is the only place these checks live: `/diagrams` opens one and
            `/diagrams/batch` opens several, and both have to refuse for the
            same reasons.
            """
            info = st.rdb
            if info is None:
                return None, (409, "nenhum RDB carregado")
            entry = find_gle(info, relay, gle)
            if entry is None or not entry.fs_path.is_file():
                return None, (404, f"GLE não encontrado: {relay} / {gle}")
            ip = (ip_raw or "").strip()
            if ip and not _valid_ipv4(ip):
                return None, (400, f"IP inválido em {relay}: {ip_raw}")
            if not ip and not defaults.no_relay:
                # Sem IP o diagrama abre igual, so nunca vai poder conectar --
                # e' melhor dizer agora do que deixar o botao morto na tela.
                return None, (400, f"IP do relé {relay} é obrigatório")

            # Resolve the relay model (governs derived_bits, layout and read
            # mode). With no JSON in relay_models/, we carry on with defaults.
            relay_model = None
            rel = next((r for r in info.relays if r.name == relay), None)
            if rel is not None and rel.model:
                relay_model = relay_models.lookup(rel.model)
                if relay_model is not None:
                    logger.info("[glv] modelo do rele: %s -> %s", rel.model,
                                relay_model.source_path.name
                                if relay_model.source_path else relay_model.model)
                else:
                    logger.info("[glv] modelo %r sem JSON em relay_models/; "
                                "usando defaults.", rel.model)
            return (entry.fs_path, relay_model, ip), None

        def _create_diagram(self):
            body, _ = self._body()
            try:
                payload = json.loads(body or b"{}")
                relay = str(payload["relay"])
                gle = str(payload["gle"])
                ip_raw = str(payload.get("ip") or "")
            except (json.JSONDecodeError, KeyError, ValueError, TypeError):
                self._send_json(400, {"error": "bad request"})
                return
            scan_mode = str(payload.get("scan_mode") or defaults.scan_mode)
            scd_sha = (str(payload.get("scd_sha") or "").strip() or None)
            ied = str(payload.get("ied") or "").strip()
            st = self.sess()
            if len(st.diagrams) >= defaults.max_diagrams:
                self._send_json(409, {
                    "error": f"limite de {defaults.max_diagrams} diagramas "
                             f"abertos; feche um antes de abrir outro"})
                return
            resolved, err = self._resolve_gle(st, relay, gle, ip_raw)
            if err is not None:
                self._send_json(err[0], {"error": err[1]})
                return
            gle_path, relay_model, ip = resolved
            scd_ied, err = self._resolve_ied(scd_sha, relay, ied)
            if err is not None:
                self._send_json(err[0], {"error": err[1]})
                return
            # Only MMS overrides the port. `DEFAULT_PORTS.get(scan_mode, ...)`
            # returned 23 for telnet mode and rode over config.ini's
            # `[tcp] port` -- a substation behind a terminal server or a
            # port-forward (`port = 2001`) started connecting on 23, in
            # silence. The paradox gave the accident away: an UNKNOWN
            # scan_mode honoured config.ini and the documented "telnet" did
            # not.
            port = (DEFAULT_PORTS[SCAN_MMS] if scan_mode == SCAN_MMS
                    else defaults.port)
            scd_path, scd_name = self._resolve_scd(scd_sha)
            d = _open_diagram(st, gle_path, relay, gle, ip, port, relay_model,
                              scan_mode=scan_mode, scd_sha=scd_sha,
                              scd_path=scd_path, scd_name=scd_name,
                              scd_ied=scd_ied)
            logger.info("[glv] diagrama %s aberto: %s / %s em %s:%d (modo "
                        "%s, desconectado)", d.id, relay, gle,
                        ip or "(sem IP)", port, scan_mode)
            self._send_json(200, {"id": d.id, **self._tabs_payload(st)})

        def _create_diagrams_batch(self):
            """Open several GLEs at once, ticked in the selector.

            Validates the WHOLE list before opening anything: a half-done
            batch is worse than no batch -- nobody knows what got in without
            counting the tabs. Past validation, only a render failure drops
            one item, and the others keep opening.
            """
            body, _ = self._body()
            try:
                payload = json.loads(body or b"{}")
                raw = payload["items"]
                if not isinstance(raw, list) or not raw:
                    raise ValueError("lista vazia")
                items = [(str(it["relay"]), str(it["gle"]),
                          str(it.get("ip") or ""),
                          str(it.get("scan_mode") or defaults.scan_mode),
                          (str(it.get("scd_sha") or "").strip() or None),
                          str(it.get("ied") or "").strip())
                         for it in raw]
            except (json.JSONDecodeError, KeyError, ValueError, TypeError):
                self._send_json(400, {"error": "bad request"})
                return

            st = self.sess()
            free = defaults.max_diagrams - len(st.diagrams)
            if len(items) > free:
                self._send_json(409, {
                    "error": f"{len(items)} GLE selecionados e {free} vaga(s) "
                             f"de {defaults.max_diagrams}; feche uma aba ou "
                             f"desmarque itens"})
                return

            resolved, problems = [], []
            for relay, gle, ip_raw, scan_mode, scd_sha, ied in items:
                data, err = self._resolve_gle(st, relay, gle, ip_raw)
                if err is None:
                    scd_ied, err = self._resolve_ied(scd_sha, relay, ied)
                if err is None:
                    resolved.append((relay, gle, data, scan_mode, scd_sha,
                                     scd_ied))
                else:
                    problems.append(err[1])
            if problems:
                self._send_json(400, {"error": problems[0],
                                      "errors": problems})
                return

            job = self.job()
            ids, errors = [], []
            total = len(resolved)
            for i, (relay, gle, data, scan_mode, scd_sha,
                    scd_ied) in enumerate(resolved):
                gle_path, relay_model, ip = data
                # Mesma regra do `_create_diagram`: so' o MMS troca a porta,
                # o resto respeita o `[tcp] port` do config.ini.
                port = (DEFAULT_PORTS[SCAN_MMS] if scan_mode == SCAN_MMS
                        else defaults.port)
                scd_path, scd_name = self._resolve_scd(scd_sha)
                job.fraction(f"Renderizando {gle} ({i + 1}/{total})", i, total)
                try:
                    d = _open_diagram(st, gle_path, relay, gle, ip, port,
                                      relay_model, scan_mode=scan_mode,
                                      scd_sha=scd_sha, scd_path=scd_path,
                                      scd_name=scd_name, scd_ied=scd_ied)
                except Exception as e:   # one bad GLE must not take the batch with it
                    logger.exception("[glv] falha ao abrir %s / %s", relay, gle)
                    errors.append(f"{relay} / {gle}: {e}")
                    continue
                ids.append(d.id)
                logger.info("[glv] diagrama %s aberto: %s / %s em %s:%d (modo "
                            "%s, desconectado)", d.id, relay, gle,
                            ip or "(sem IP)", port, scan_mode)
            job.finish(f"{len(ids)} diagrama(s) aberto(s)")
            if ids:
                # `_open_diagram` left the last one active; the tab the client
                # opens is the batch's first, so that is the one that stays.
                st.active = ids[0]
            self._send_json(200, {"ids": ids, "errors": errors,
                                  **self._tabs_payload(st)})

        # -- notas -----------------------------------------------------------

        def _notes_post(self, route: str, qs):
            st, d = self._diagram(qs)
            if d is None:
                return
            body, length = self._body()
            if route == "/note" and length > NOTE_MAX_BYTES:
                self._send(413, '{"error":"payload too large"}',
                           "application/json")
                return

            if route == "/group-state":
                try:
                    data = json.loads(body or b"{}")
                    gid = str(data["group_id"])
                    checked = bool(data["checked"])
                except (json.JSONDecodeError, KeyError, ValueError, TypeError):
                    self._send(400, '{"error":"bad request"}', "application/json")
                    return
                try:
                    d.notes.set_group(gid, checked)
                except OSError as e:
                    self._send(500, json.dumps({"error": str(e)}),
                               "application/json")
                    return
                self._send(200, "{}", "application/json")
                return

            if route == "/note":
                try:
                    data = json.loads(body or b"{}")
                    scope = str(data.get("scope", "relay"))
                    html_body = str(data.get("html", ""))
                    page_id = str(data.get("page", "")) if scope == "page" else ""
                except (json.JSONDecodeError, ValueError, TypeError):
                    self._send(400, '{"error":"bad request"}', "application/json")
                    return
                if scope not in ("relay", "page"):
                    self._send(400, '{"error":"invalid scope"}', "application/json")
                    return
                if scope == "page" and not page_id:
                    self._send(400, '{"error":"missing page id"}',
                               "application/json")
                    return
                if len(html_body) > NOTE_MAX_BYTES:
                    self._send(413, '{"error":"payload too large"}',
                               "application/json")
                    return
                try:
                    d.notes.set_note(scope, page_id, html_body)
                except OSError as e:
                    self._send(500, json.dumps({"error": str(e)}),
                               "application/json")
                    return
                self._send(200, "{}", "application/json")
                return

            # /highlights
            try:
                data = json.loads(body or b"{}")
                page = str(data["page"])
                item_id = str(data["item_id"])
                highlighted = bool(data["highlighted"])
            except (json.JSONDecodeError, KeyError, ValueError, TypeError):
                self._send(400, '{"error":"bad request"}', "application/json")
                return
            try:
                d.notes.set_highlight(page, item_id, highlighted)
            except OSError as e:
                self._send(500, json.dumps({"error": str(e)}), "application/json")
                return
            self._send(200, "{}", "application/json")

    return Handler
