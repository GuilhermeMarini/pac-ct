"""A bit the SCD addresses more than once: which address is read, and who
chooses.

The field case this pins, measured live on a SEL-2440 (QCD1_TFE_UPC1) whose
RB01 was 0 while the GLV painted it 1. SEL Architect gives RB01 a plain
`db:RB01` on three status attributes -- `RBGGIO1.SPCSO01` (BOOLEAN),
`PRBGGIO1.SPCSO01` (BOOLEAN) and `DPCGGIO1.DPCSO1` (Dbpos) -- and the double
point is first in the file. The three tied on their DA's name, document order
picked the Dbpos, py61850 answered it as the string `"00"`, and the poll loop
painted `int(bool("00"))`, which is 1.

Three things are fixed and each is pinned here: the BOOLEAN wins (sellib
ranks by `bType`), a plain Dbpos that IS read decodes `"00"` and `"01"` as 0,
and when the relay serves a bit at several readable addresses the user can
pick which one the diagram polls.
"""
from __future__ import annotations

import json
import logging
import threading

import pytest

from pacct.web.glv import address_choices
from pacct.web.glv.mms_map import plain_bit, resolve_map
from pacct.web.glv.state import LiveState

pytest.importorskip("py61850")

from pacct.web.glv.transport.mms import MmsTransport  # noqa: E402

LOG = logging.getLogger("test")
LD = "DPACCON"

# A SEL-2440's control LD as the SCD of the substation writes it, reduced to
# the remote bits that matter: RB01 on three status attributes (and a command),
# RB02 on a BOOLEAN only, RB05 on an INT32 only (an INS: not a bit), RB07 on a
# Dbpos only.
SCD = (
    '<?xml version="1.0"?>'
    '<SCL xmlns="http://www.iec.ch/61850/2003/SCL"><IED name="DPAC">'
    '<AccessPoint name="S1"><Server><LDevice inst="CON">'
    '<LN0 lnType="T_LLN0" lnClass="LLN0" inst=""/>'
    '<LN lnType="T_DPC" prefix="DPC" lnClass="GGIO" inst="1">'
    '<DOI name="DPCSO1"><DAI name="stVal" sAddr="db:RB01"/>'
    '<SDI name="Oper"><DAI name="ctlVal" sAddr="db:RB01:RB02"/></SDI></DOI>'
    '<DOI name="DPCSO2"><DAI name="stVal" sAddr="db:RB07"/></DOI>'
    '</LN>'
    '<LN lnType="T_SPC" prefix="RB" lnClass="GGIO" inst="1">'
    '<DOI name="SPCSO01">'
    '<SDI name="Oper"><DAI name="ctlVal" sAddr="db:RB01"/></SDI>'
    '<DAI name="stVal" sAddr="db:RB01"/></DOI>'
    '<DOI name="SPCSO02"><DAI name="stVal" sAddr="db:RB02"/></DOI>'
    '<DOI name="ISCSO1"><DAI name="stVal" sAddr="db:RB05"/></DOI>'
    '</LN>'
    '<LN lnType="T_SPC" prefix="PRB" lnClass="GGIO" inst="1">'
    '<DOI name="SPCSO01"><DAI name="stVal" sAddr="db:RB01"/></DOI>'
    '</LN></LDevice></Server></AccessPoint></IED>'
    '<DataTypeTemplates>'
    '<LNodeType id="T_LLN0" lnClass="LLN0"/>'
    '<LNodeType id="T_DPC" lnClass="GGIO">'
    '<DO name="DPCSO1" type="T_DPCDO"/><DO name="DPCSO2" type="T_DPCDO"/>'
    '</LNodeType>'
    '<LNodeType id="T_SPC" lnClass="GGIO">'
    '<DO name="SPCSO01" type="T_SPCDO"/><DO name="SPCSO02" type="T_SPCDO"/>'
    '<DO name="ISCSO1" type="T_INSDO"/></LNodeType>'
    '<DOType id="T_DPCDO" cdc="DPC">'
    '<DA name="stVal" fc="ST" bType="Dbpos"/>'
    '<DA name="Oper" fc="CO" bType="Struct" type="T_Oper"/></DOType>'
    '<DOType id="T_SPCDO" cdc="SPC">'
    '<DA name="stVal" fc="ST" bType="BOOLEAN"/>'
    '<DA name="Oper" fc="CO" bType="Struct" type="T_Oper"/></DOType>'
    '<DOType id="T_INSDO" cdc="INS">'
    '<DA name="stVal" fc="ST" bType="INT32"/></DOType>'
    '<DAType id="T_Oper"><BDA name="ctlVal" bType="BOOLEAN"/></DAType>'
    '</DataTypeTemplates></SCL>')

# What the relay's GetLogicalDeviceDirectory would list for those attributes.
DIRECTORY = [
    "DPCGGIO1$ST$DPCSO1$stVal", "DPCGGIO1$CO$DPCSO1$Oper$ctlVal",
    "DPCGGIO1$ST$DPCSO2$stVal",
    "RBGGIO1$ST$SPCSO01$stVal", "RBGGIO1$CO$SPCSO01$Oper$ctlVal",
    "RBGGIO1$ST$SPCSO02$stVal", "RBGGIO1$ST$ISCSO1$stVal",
    "PRBGGIO1$ST$SPCSO01$stVal",
]

RB = f"{LD}/RBGGIO1$ST$SPCSO01$stVal"
PRB = f"{LD}/PRBGGIO1$ST$SPCSO01$stVal"
DPC = f"{LD}/DPCGGIO1$ST$DPCSO1$stVal"


@pytest.fixture
def scd(tmp_path):
    path = tmp_path / "dpac.scd"
    path.write_text(SCD, encoding="utf-8")
    return path


@pytest.fixture
def candidates(scd):
    from sellib.scl.read import sel_address_candidates
    return sel_address_candidates(scd)["DPAC"]


@pytest.fixture(autouse=True)
def choices_dir(tmp_path, monkeypatch):
    """The choices go to `cache/`: never the real one from a test."""
    d = tmp_path / "cache"
    monkeypatch.setattr(address_choices, "CACHE_DIR", d)
    return d


def _resolve(candidates, wanted, choices=None):
    return resolve_map(wanted=wanted, directory={"CON": DIRECTORY},
                       ld_by_suffix={"CON": LD}, scd_candidates=candidates,
                       choices=choices)


# -- decoding a value read at a plain address ---------------------------------

@pytest.mark.parametrize("value, bit", [
    (True, 1), (False, 0),
    ("10", 1),             # Dbpos on
    ("01", 0),             # Dbpos off
    ("00", 0),             # Dbpos intermediate: what RB01's double point answered
])
def test_a_plain_reading_is_the_bit(value, bit):
    assert plain_bit(value) == bit


@pytest.mark.parametrize("value", [
    "11",                  # Dbpos bad-state: the relay says not to trust it
    5, 0, 1, 1.0,          # an INT32/float is not a bit, whatever its value
    "1", "abc", "",        # not a Dbpos shape
    None, {"error": "object-non-existent"},
])
def test_anything_else_is_no_reading_rather_than_an_invented_one(value):
    assert plain_bit(value) is None


# -- which address wins, and which ones are offered ---------------------------

def test_rb01_reads_the_boolean_and_not_the_double_point_ahead_of_it(candidates):
    m = _resolve(candidates, {"RB01"})
    assert m.points["RB01"].ref == RB
    assert m.points["RB01"].btype == "BOOLEAN"


def test_every_served_status_address_is_offered_best_first(candidates):
    """The command (`Oper.ctlVal`) is a candidate in the SCD but never a
    reading, so it is not offered."""
    m = _resolve(candidates, {"RB01"})
    assert [p.ref for p in m.alternatives["RB01"]] == [RB, PRB, DPC]


def test_a_bit_with_one_address_is_not_offered_a_choice(candidates):
    m = _resolve(candidates, {"RB02"})
    assert "RB02" in m.points
    assert m.alternatives == {}


def test_the_users_choice_is_read_instead(candidates):
    m = _resolve(candidates, {"RB01"}, choices={"RB01": DPC})
    assert m.points["RB01"].ref == DPC
    # The list stays in rank order: the choice moves the reading, not the
    # ranking, so "padrão" on screen still names the first.
    assert m.alternatives["RB01"][0].ref == RB


def test_a_choice_that_is_no_longer_a_candidate_is_ignored(candidates):
    """Another SCD revision, another relay: a file left behind costs nothing."""
    m = _resolve(candidates, {"RB01"},
                 choices={"RB01": f"{LD}/XGGIO1$ST$Ind01$stVal"})
    assert m.points["RB01"].ref == RB


def test_an_address_the_relay_does_not_serve_is_not_offered(candidates):
    directory = [n for n in DIRECTORY if not n.startswith("PRBGGIO1")]
    m = resolve_map(wanted={"RB01"}, directory={"CON": directory},
                    ld_by_suffix={"CON": LD}, scd_candidates=candidates)
    assert [p.ref for p in m.alternatives["RB01"]] == [RB, DPC]


def test_an_integer_status_is_not_a_bit(candidates):
    """An INS's `stVal` passed the name test (`stVal` is a "boolean status"
    DA) and would have been painted as `int(bool(n))`. Measured on the
    substation SCD: 1,840 plain INT32 addresses."""
    m = _resolve(candidates, {"RB05"})
    assert "RB05" not in m.points
    assert m.coverage({"RB05"}).missing == ("RB05",)


def test_a_double_point_alone_is_still_read(candidates):
    m = _resolve(candidates, {"RB07"})
    assert m.points["RB07"].item == "DPCGGIO1$ST$DPCSO2$stVal"


def test_the_one_address_form_still_resolves(scd):
    """`scd_points` (one `ScdPoint` per bit) is still accepted, and offers
    nothing to choose from."""
    from sellib.scl.read import sel_short_addresses
    m = resolve_map(wanted={"RB01"}, directory={"CON": DIRECTORY},
                    ld_by_suffix={"CON": LD},
                    scd_points=sel_short_addresses(scd)["DPAC"])
    assert m.points["RB01"].ref == RB
    assert m.alternatives == {}


# -- the transport: polling, choosing, remembering ----------------------------

class _Client:
    """Answers a fixed value per item and records every batch."""

    def __init__(self, values):
        self.values = values
        self.asked: list = []

    def read_refs(self, refs):
        refs = list(refs)
        self.asked.append(refs)
        return [self.values.get(item, {"error": "object-non-existent"})
                for _, item in refs]

    def close(self):
        pass


def _transport(scd, values):
    """An MMS transport past `connect()`: client, LDs and directory in place,
    so `prepare_bits` runs the real resolution against the SCD."""
    t = MmsTransport("192.0.2.10", 102, relay_model=None, logger=LOG,
                     scd_path=scd, ied_name="DPAC")
    t._client = _Client(values)
    t._lds = [LD]
    t._directory_by_ld = {LD: list(DIRECTORY)}
    return t


def _one_turn(t, state, wanted=None):
    if wanted is not None:
        state.set_wanted_bits(wanted)
    before = state.snapshot()["ts"]
    stop = threading.Event()
    th = threading.Thread(target=t.poll, args=(state, 0.01, stop, None),
                          daemon=True)
    th.start()
    for _ in range(300):
        if state.snapshot()["ts"] != before:
            break
        threading.Event().wait(0.01)
    stop.set()
    th.join(timeout=3.0)
    assert not th.is_alive()


FIELD = {   # what QCD1_TFE_UPC1 answered, with RB01 at 0
    "RBGGIO1$ST$SPCSO01$stVal": False,
    "PRBGGIO1$ST$SPCSO01$stVal": False,
    "DPCGGIO1$ST$DPCSO1$stVal": "00",
    "RBGGIO1$ST$SPCSO02$stVal": False,
    "DPCGGIO1$ST$DPCSO2$stVal": "10",
}


def test_rb01_reads_0_on_the_relay_that_painted_it_1(scd):
    t = _transport(scd, FIELD)
    t.prepare_bits({"RB01"})
    state = LiveState()
    _one_turn(t, state)
    assert state.snapshot()["digitals"] == {"RB01": 0}


def test_choosing_the_double_point_still_reads_0(scd):
    """The same relay, with the user deliberately polling `DPCSO1`: `"00"`
    is 0, not `bool("00")`."""
    t = _transport(scd, FIELD)
    t.prepare_bits({"RB01"})
    assert t.choose_address("RB01", DPC) is True
    state = LiveState()
    _one_turn(t, state)
    assert state.snapshot()["digitals"] == {"RB01": 0}
    assert t._client.asked[-1] == [(LD, "DPCGGIO1$ST$DPCSO1$stVal")]


def test_a_double_point_on_is_1_and_bad_state_is_no_reading(scd):
    t = _transport(scd, dict(FIELD, **{"DPCGGIO1$ST$DPCSO2$stVal": "11"}))
    t.prepare_bits({"RB07"})
    state = LiveState()
    _one_turn(t, state)
    assert state.snapshot()["digitals"] == {}
    assert "leitura parcial" in state.snapshot()["error"]


def test_the_alternatives_are_read_only_while_somebody_asks(scd):
    t = _transport(scd, FIELD)
    t.prepare_bits({"RB01", "RB02"})
    state = LiveState()
    _one_turn(t, state)
    assert {i for _, i in t._client.asked[-1]} == {
        "RBGGIO1$ST$SPCSO01$stVal", "RBGGIO1$ST$SPCSO02$stVal"}

    t.address_choices({"RB01", "RB02"})          # the panel opens
    _one_turn(t, state)
    asked = {i for _, i in t._client.asked[-1]}
    assert {"PRBGGIO1$ST$SPCSO01$stVal", "DPCGGIO1$ST$DPCSO1$stVal"} <= asked
    # Read, but never painted and never counted against the page.
    assert state.snapshot()["digitals"] == {"RB01": 0, "RB02": 0}
    assert state.snapshot()["error"] == ""

    t._alt_until = 0.0                           # the panel closed long ago
    _one_turn(t, state)
    assert len(t._client.asked[-1]) == 2
    assert t._alt_values == {}


def test_the_panel_shows_every_address_and_what_it_reads(scd):
    t = _transport(scd, FIELD)
    t.prepare_bits({"RB01", "RB02"})
    t.address_choices({"RB01", "RB02"})
    _one_turn(t, LiveState())
    out = t.address_choices({"RB01", "RB02"})
    assert [r["bit"] for r in out["bits"]] == ["RB01"]
    row = out["bits"][0]
    assert row["chosen"] == row["default"] == RB
    assert row["user_choice"] is False
    assert row["mixed_types"] is True
    assert row["diverge"] is False                 # "00" and False agree now
    assert [(c["ref"], c["btype"], c["value"], c["reading"])
            for c in row["candidates"]] == [
        (RB, "BOOLEAN", False, 0), (PRB, "BOOLEAN", False, 0),
        (DPC, "Dbpos", "00", 0)]


def test_readings_that_disagree_are_flagged(scd):
    t = _transport(scd, dict(FIELD, **{"PRBGGIO1$ST$SPCSO01$stVal": True}))
    t.prepare_bits({"RB01"})
    t.address_choices({"RB01"})
    _one_turn(t, LiveState())
    assert t.address_choices({"RB01"})["bits"][0]["diverge"] is True


def test_a_choice_survives_a_reconnect(scd, choices_dir):
    t = _transport(scd, FIELD)
    t.prepare_bits({"RB01"})
    assert t.choose_address("RB01", PRB)
    on_disk = json.loads((choices_dir / "mms_address_DPAC.json").read_text())
    assert on_disk["choices"] == {"RB01": PRB}

    again = _transport(scd, FIELD)                # a new connection
    again.prepare_bits({"RB01"})
    assert again._map.points["RB01"].ref == PRB
    assert again.address_choices({"RB01"})["bits"][0]["user_choice"] is True


def test_choosing_the_default_again_forgets_the_choice(scd, choices_dir):
    t = _transport(scd, FIELD)
    t.prepare_bits({"RB01"})
    t.choose_address("RB01", DPC)
    assert t.choose_address("RB01", None) is True
    assert t._map.points["RB01"].ref == RB
    assert not (choices_dir / "mms_address_DPAC.json").exists()


def test_an_address_that_is_not_a_candidate_is_refused(scd):
    t = _transport(scd, FIELD)
    t.prepare_bits({"RB01", "RB02"})
    assert t.choose_address("RB01", f"{LD}/RBGGIO1$ST$SPCSO02$stVal") is False
    assert t.choose_address("RB02", RB) is False       # RB02 has one address
    assert t._map.points["RB01"].ref == RB


def test_nothing_to_choose_before_there_is_a_map(scd):
    t = _transport(scd, FIELD)
    assert t.address_choices({"RB01"}) is None
    assert t.choose_address("RB01", DPC) is False


def test_a_broken_choices_file_is_no_choice(choices_dir):
    choices_dir.mkdir(parents=True)
    (choices_dir / "mms_address_DPAC.json").write_text("{nope")
    assert address_choices.load("DPAC") == {}


# -- the routes ---------------------------------------------------------------

class _FakeTransport:
    def __init__(self, payload, accept=True):
        self.payload, self.accept = payload, accept
        self.asked = None
        self.chosen: list = []

    def address_choices(self, bits):
        self.asked = set(bits)
        return self.payload

    def choose_address(self, bit, ref):
        self.chosen.append((bit, ref))
        return self.accept


class _FakeLink:
    def __init__(self, transport):
        self.transport = transport


def _diagram(link=None):
    from pacct.web.glv.diagram import GlvDiagram
    d = GlvDiagram("d1", relay_name="DPAC", gle_name="GL1", gle_path=None,
                   ip="192.0.2.10", port=102, relay_model=None, logger=LOG)
    d.bits_per_page = {"p1": ["RB01", "RB02"]}
    d.link = link
    return d


def _handler(tmp_path, diagram, path, body=b""):
    import io

    from pacct.web.glv.handler import GlvDefaults, build_glv_handler
    from pacct.web.session import SessionManager

    sessions = SessionManager(root=tmp_path / "sessions", logger=LOG)
    Handler = build_glv_handler(LOG, sessions, GlvDefaults(port=23))
    sess, _ = sessions.resolve(None)
    h = Handler.__new__(Handler)
    h.session = sess
    h.mount_prefix = "/glv"
    h.path = path
    h.headers = {"Content-Length": str(len(body))}
    h.rfile = io.BytesIO(body)
    st = h.sess()
    st.diagrams[diagram.id] = diagram
    st.order.append(diagram.id)
    st.active = diagram.id
    sent: list = []
    h._send = lambda code, body, ctype: sent.append((code, body))
    h._send_json = lambda code, payload: sent.append((code, payload))
    return h, sent


PAYLOAD = {"bits": [{"bit": "RB01", "chosen": RB, "default": RB}], "ied": "DPAC"}


def test_get_asks_about_the_open_page_only(tmp_path):
    t = _FakeTransport(PAYLOAD)
    h, sent = _handler(tmp_path, _diagram(_FakeLink(t)),
                       "/addresses?d=d1&page=p1")
    h.do_GET()
    assert sent == [(200, {"available": True, "scan_mode": "telnet", **PAYLOAD})]
    assert t.asked == {"RB01", "RB02"}


def test_a_disconnected_diagram_cannot_tell(tmp_path):
    h, sent = _handler(tmp_path, _diagram(), "/addresses?d=d1&page=p1")
    h.do_GET()
    assert sent[0][0] == 200
    assert sent[0][1]["available"] is False and sent[0][1]["bits"] == []


def test_an_unknown_page_cannot_tell_either(tmp_path):
    t = _FakeTransport(PAYLOAD)
    h, sent = _handler(tmp_path, _diagram(_FakeLink(t)),
                       "/addresses?d=d1&page=nope")
    h.do_GET()
    assert sent[0][1]["available"] is False
    assert t.asked is None


def test_post_changes_the_address_and_answers_the_page(tmp_path):
    t = _FakeTransport(PAYLOAD)
    body = json.dumps({"bit": "RB01", "ref": DPC}).encode()
    h, sent = _handler(tmp_path, _diagram(_FakeLink(t)),
                       "/addresses?d=d1&page=p1", body)
    h.do_POST()
    assert t.chosen == [("RB01", DPC)]
    assert sent[0][0] == 200 and sent[0][1]["available"] is True


def test_post_with_a_null_ref_restores_the_default(tmp_path):
    t = _FakeTransport(PAYLOAD)
    body = json.dumps({"bit": "RB01", "ref": None}).encode()
    h, sent = _handler(tmp_path, _diagram(_FakeLink(t)),
                       "/addresses?d=d1&page=p1", body)
    h.do_POST()
    assert t.chosen == [("RB01", None)] and sent[0][0] == 200


def test_post_refused_by_the_transport_is_409(tmp_path):
    t = _FakeTransport(PAYLOAD, accept=False)
    body = json.dumps({"bit": "RB01", "ref": "x"}).encode()
    h, sent = _handler(tmp_path, _diagram(_FakeLink(t)),
                       "/addresses?d=d1&page=p1", body)
    h.do_POST()
    assert sent[0][0] == 409 and "error" in sent[0][1]


@pytest.mark.parametrize("body", [
    b"{}", b'{"ref": "x"}', b'{"bit": "RB01", "ref": 5}', b"[1, 2]", b"{nope",
])
def test_post_without_a_usable_body_is_400(tmp_path, body):
    t = _FakeTransport(PAYLOAD)
    h, sent = _handler(tmp_path, _diagram(_FakeLink(t)),
                       "/addresses?d=d1&page=p1", body)
    h.do_POST()
    assert sent[0][0] == 400
    assert t.chosen == []


def test_post_on_a_disconnected_diagram_is_409(tmp_path):
    body = json.dumps({"bit": "RB01", "ref": DPC}).encode()
    h, sent = _handler(tmp_path, _diagram(), "/addresses?d=d1", body)
    h.do_POST()
    assert sent[0][0] == 409


# -- the GOOSE source layer sees every address too -----------------------------

def test_vb_source_indexes_every_address_of_a_bit(scd):
    """An ExtRef subscribes to whichever attribute was dragged into the
    dataset. Indexing only the best-ranked address left a subscription to
    `PRBGGIO1.SPCSO01` answering "no bit"."""
    from sellib.scl.read import sel_address_candidates
    by_addr = {(p.ld_inst, p.ln, p.do, p.da): bit
               for bit, ps in sel_address_candidates(scd)["DPAC"].items()
               for p in ps}
    assert by_addr[("CON", "PRBGGIO1", "SPCSO01", "stVal")] == "RB01"
    assert by_addr[("CON", "DPCGGIO1", "DPCSO1", "stVal")] == "RB01"
