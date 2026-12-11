"""The IED chosen on the selection screen, from the list to the diagram.

An RDB and an SCD are written by different tools and spell the same relay
differently: on `samples/substation_demo`, 10 of the 27 relays have another
name in the SCD. The address settles those ten, but a relay whose address is
not in the SCD either could not be pointed at its IED at all. `/match-ieds`
hands the screen the list and the match to pre-select, and the choice travels
in the POST that opens the diagram.
"""

from __future__ import annotations

import logging

import pytest

from pacct.web.glv import scd_ieds
from pacct.web.glv.handler import GlvDefaults, build_glv_handler
from pacct.web.glv.transport import SCAN_MMS
from tests import gle_fixtures as fx
from tests.web_harness import build, fake_rdb

_RELAY = "QPC4_TR1_UPC1"          # what the RDB calls it
_IED = "QPC4_TR01_UPC1"           # what the SCD calls it
_OTHER = "QPC4_TR01_UPC2"         # the relay beside it
_SCD = fx.scd(
    fx.ied(_IED, fx.extref_signal("VB001", "deste rele", ied="PUB")),
    fx.ied(_OTHER, fx.extref_signal("VB002", "do vizinho", ied="PUB")),
    ips={_IED: "192.0.2.30", _OTHER: "192.0.2.31"},
)
_SHA = "b" * 64
_GLE = (b'<?xml version="1.0" encoding="utf-8"?>\r\n'
        b'<editor version="1.0"><page name="GL1"><elements /></page></editor>\r\n')


def _harness(tmp_path, scd: bytes = _SCD):
    h = build(build_glv_handler, tmp_path, GlvDefaults())
    path = tmp_path / "projeto.scd"
    path.write_bytes(scd)
    h.add_scd(path, sha=_SHA)
    st = h.sessions.state(h.session, "glv", h.handler.state_factory)
    st.rdb = fake_rdb(tmp_path, {_RELAY: {"GL1.gle": _GLE}})
    return h, st


def _open(h, **over):
    return h.post("/diagrams", {"relay": _RELAY, "gle": "GL1",
                                "ip": "192.0.2.99", "scd_sha": _SHA, **over})


# -- the list ------------------------------------------------------------------

def test_the_route_lists_the_ieds_and_matches_each_relay(tmp_path):
    h, _ = _harness(tmp_path)
    r = h.post("/match-ieds", {"scd_sha": _SHA, "relays": [
        {"relay": _RELAY, "ip": "192.0.2.30"},
        {"relay": _OTHER, "ip": "192.168.1.2"},
        {"relay": "SEM_PAR", "ip": ""},
    ]})
    assert r.status == 200
    data = r.json()
    assert [i["name"] for i in data["ieds"]] == [_IED, _OTHER]
    assert data["matches"] == {
        _RELAY: {"ied": _IED, "by": "IP"},
        _OTHER: {"ied": _OTHER, "by": "nome"},
    }


def test_the_scd_is_read_once_for_many_questions(tmp_path, monkeypatch):
    """The screen asks again on every edit of an IP, and a real SCD takes
    0.6 to 1.2 s to read. Fails if the parse moves onto the keystroke."""
    reads = []
    real = scd_ieds.read
    monkeypatch.setattr(scd_ieds, "read",
                        lambda p: reads.append(p) or real(p))
    h, _ = _harness(tmp_path)
    for ip in ("192.0.2.3", "192.0.2.30"):
        h.post("/match-ieds", {"scd_sha": _SHA,
                               "relays": [{"relay": _RELAY, "ip": ip}]})
    assert _open(h, ied=_IED).status == 200
    assert len(reads) == 1


def test_an_scd_that_left_the_project_is_404(tmp_path):
    h, _ = _harness(tmp_path)
    r = h.post("/match-ieds", {"scd_sha": "f" * 64, "relays": []})
    assert r.status == 404
    assert "projeto" in r.json()["error"]


def test_an_unreadable_scd_is_refused_with_its_name(tmp_path):
    h, _ = _harness(tmp_path, scd=b"nao e' xml")
    r = h.post("/match-ieds", {"scd_sha": _SHA, "relays": []})
    assert r.status == 422
    assert "projeto.scd" in r.json()["error"]


@pytest.mark.parametrize("relays", [None, "QPC1", [1], [{"ip": "192.0.2.30"}]])
def test_a_body_without_a_relay_list_is_400(tmp_path, relays):
    h, _ = _harness(tmp_path)
    r = h.post("/match-ieds", {"scd_sha": _SHA, "relays": relays})
    assert r.status == 400


# -- opening with a choice -----------------------------------------------------

def test_the_chosen_ied_is_the_one_the_vb_source_reads(tmp_path):
    """Neither the name nor the address of this relay is in the SCD."""
    h, _ = _harness(tmp_path)
    assert _open(h, ied=_IED).status == 200
    data = h.get("/vb-source").json()
    assert data["ied"] == _IED
    assert list(data["sources"]) == ["VB001"]


def test_the_choice_beats_the_address(tmp_path):
    h, _ = _harness(tmp_path)
    _open(h, ied=_IED, ip="192.0.2.31")      # the neighbour's address
    assert h.get("/vb-source").json()["ied"] == _IED


def test_the_chosen_ied_reaches_the_mms_transport_as_final(tmp_path):
    h, st = _harness(tmp_path)
    _open(h, ied=_IED, scan_mode=SCAN_MMS)
    t = _transport(st)
    assert (t.ied_name, t.ied_chosen) == (_IED, True)


def test_without_a_choice_the_rdb_name_is_still_only_a_hint(tmp_path):
    """Opening with nothing selected behaves as it did before the list
    existed."""
    h, st = _harness(tmp_path)
    _open(h, scan_mode=SCAN_MMS)
    t = _transport(st)
    assert (t.ied_name, t.ied_chosen) == (_RELAY, False)


def _transport(st):
    d = st.diagrams[st.active]
    return d._make_transport(ip=d.ip, port=d.port, acc_password="",
                             relay_model=None, logger=logging.getLogger("test"))


def test_an_ied_that_is_not_in_the_scd_is_refused(tmp_path):
    """The screen only offers names that are there, so this is a stale page.
    Opening anyway would show an empty map under a relay that has one."""
    h, st = _harness(tmp_path)
    r = _open(h, ied="NAO_EXISTE")
    assert r.status == 400
    assert "NAO_EXISTE" in r.json()["error"]
    assert not st.diagrams


def test_a_choice_whose_scd_left_the_project_opens_without_either(tmp_path):
    """Same degradation an SCD gone from the project already had: the diagram
    opens, with nothing to read an IED out of."""
    h, st = _harness(tmp_path)
    assert _open(h, ied=_IED, scd_sha="f" * 64).status == 200
    d = st.diagrams[st.active]
    assert d.scd_path is None
    assert d.scd_ied == ""


# -- the batch -----------------------------------------------------------------

def _batch(h, *ieds):
    return h.post("/diagrams/batch", {"items": [
        {"relay": _RELAY, "gle": "GL1", "ip": "192.0.2.99",
         "scd_sha": _SHA, "ied": ied} for ied in ieds]})


def test_each_item_of_a_batch_carries_its_own_ied(tmp_path):
    h, st = _harness(tmp_path)
    r = _batch(h, _IED, _OTHER)
    assert r.status == 200
    assert [st.diagrams[i].scd_ied for i in r.json()["ids"]] == [_IED, _OTHER]


def test_one_bad_ied_refuses_the_whole_batch(tmp_path):
    """Same rule as a bad IP: a half-opened batch is worse than none."""
    h, st = _harness(tmp_path)
    r = _batch(h, _IED, "NAO_EXISTE")
    assert r.status == 400
    assert not st.diagrams
