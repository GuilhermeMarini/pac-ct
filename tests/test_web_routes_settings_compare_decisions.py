"""The Comparador de Ajustes' decision routes: `/decision`, the station on
`/diff`, and the stations `/state` lists for the page's suggestions.

The values decided on are read by the server, never taken from the page, and
what it cannot record is refused. Every harness here keeps its decisions in a
file under `tmp_path`, so the suite never touches the real `cache/`.
"""

from __future__ import annotations

import pytest

from pacct.web.settings_compare import build_settings_compare_handler
from pacct.web.settings_compare.decisions import DecisionStore
from tests.web_harness import build, fake_rdb

_S1 = (b'[S1]\r\nRELAYTYPE,"SEL-411L-A"\x1c\r\n'
       b'E21P,"1"\x1c\r\nZ1P,"5.00"\x1c\r\n')
_S1_OTHER = _S1.replace(b'Z1P,"5.00"', b'Z1P,"6.50"')
_S1_THIRD = _S1.replace(b'Z1P,"5.00"', b'Z1P,"7.00"')
STATION = "SE Teste"


def _harness(tmp_path):
    h = build(build_settings_compare_handler, tmp_path,
              decisions=DecisionStore(tmp_path / "decisions.json"))
    info = fake_rdb(
        tmp_path,
        {"QPC1_TR1": {"SET_S1.TXT": _S1},
         "QPC1_TR2": {"SET_S1.TXT": _S1_OTHER},
         "QPC1_TR3": {"SET_S1.TXT": _S1_THIRD}},
        models={"QPC1_TR1": "SEL-411L-A", "QPC1_TR2": "SEL-411L-A",
                "QPC1_TR3": "SEL-411L-A"},
    )
    h.add_rdb(info)
    return h, info.sha256[:12]


def _refs(short, *names):
    return [{"rdb_key": short, "relay_name": n} for n in names]


def _decision(short, names=("QPC1_TR1", "QPC1_TR2"), **over):
    body = {"station": STATION, "relays": _refs(short, *names), "group": "S1",
            "variable": "Z1P", "field": "value", "decision": "approved"}
    body.update(over)
    return body


def _diff(h, short, names=("QPC1_TR1", "QPC1_TR2"), station=STATION):
    r = h.post("/diff", {"relays": _refs(short, *names), "groups": ["S1"],
                         "station": station})
    assert r.status == 200
    variables = {v["name"]: v for s in r.json()["groups"][0]["sections"]
                 for v in s["variables"]}
    return variables["Z1P"]


def _field(variable, name="value"):
    return next(f for f in variable["fields"] if f["name"] == name)


def test_state_lists_the_stations_with_decisions(tmp_path):
    h, short = _harness(tmp_path)
    assert h.get("/state").json()["stations"] == []
    assert h.post("/decision", _decision(short)).status == 200
    assert h.get("/state").json()["stations"] == [STATION]
    # Undoing the only decision leaves nothing to suggest.
    assert h.post("/decision", _decision(short, decision=None)).status == 200
    assert h.get("/state").json()["stations"] == []


def test_approve_then_diff_then_undo(tmp_path):
    h, short = _harness(tmp_path)
    r = h.post("/decision", _decision(short))
    assert r.status == 200
    assert r.json()["variable"]["status"] == "APPROVED"
    variable = _diff(h, short)
    assert _field(variable)["review"] == "approved"

    r = h.post("/decision", _decision(short, decision=None))
    assert r.status == 200
    variable = _diff(h, short)
    assert _field(variable)["review"] is None
    assert variable["status"] == "DIFFERENT"


def test_a_third_relay_reopens_through_the_routes(tmp_path):
    h, short = _harness(tmp_path)
    assert h.post("/decision", _decision(short)).status == 200
    field = _field(_diff(h, short, ("QPC1_TR1", "QPC1_TR2", "QPC1_TR3")))
    assert field["review"] is None
    assert set(field["reviewed"]) == {f"{short}|QPC1_TR1", f"{short}|QPC1_TR2"}


def test_a_decision_outlives_the_handler(tmp_path):
    h, short = _harness(tmp_path)
    assert h.post("/decision", _decision(short)).status == 200
    again = build(build_settings_compare_handler, tmp_path,
                  decisions=DecisionStore(tmp_path / "decisions.json"))
    again.add_rdb(h.library().list("rdb")[0].rdb)
    assert _field(_diff(again, short))["review"] == "approved"


def test_a_blank_station_is_refused(tmp_path):
    h, short = _harness(tmp_path)
    r = h.post("/decision", _decision(short, station="   "))
    assert r.status == 400
    assert "subestação" in r.json()["error"]
    variable = _diff(h, short, station="   ")
    assert not any(f["decidable"] for f in variable["fields"])


def test_a_station_that_is_not_text_counts_as_none(tmp_path):
    h, short = _harness(tmp_path)
    variable = _diff(h, short, station=7)
    assert not any(f["decidable"] for f in variable["fields"])


def test_a_body_without_a_decision_is_refused(tmp_path):
    h, short = _harness(tmp_path)
    body = _decision(short)
    del body["decision"]
    r = h.post("/decision", body)
    assert r.status == 400
    assert r.json()["error"] == "decisão ausente"
    assert DecisionStore(tmp_path / "decisions.json").stations() == []


@pytest.mark.parametrize("make", [
    pytest.param(lambda s: b"{not json", id="not-json"),
    pytest.param(lambda s: _decision(s, decision="sim"), id="bad-decision"),
    pytest.param(lambda s: _decision(s, names=("NAO_EXISTE", "QPC1_TR2")),
                 id="unknown-relay"),
    pytest.param(lambda s: _decision(s, variable="E21P", field="value"),
                 id="equal-field"),
    pytest.param(lambda s: _decision(s, variable="NAO_EXISTE"),
                 id="unknown-variable"),
    pytest.param(lambda s: _decision(s, relays="x"), id="relays-not-a-list"),
    pytest.param(lambda s: _decision(s, relays=[]), id="relays-empty"),
    pytest.param(lambda s: _decision(s, relays=["x"]), id="relay-not-a-dict"),
    pytest.param(lambda s: _decision(s, relays=[{"rdb_key": s, "relay_name": 3}]),
                 id="relay-name-not-text"),
    pytest.param(lambda s: _decision(s, group=4), id="group-not-text"),
    pytest.param(lambda s: _decision(s, variable=["Z1P"]), id="variable-not-text"),
    pytest.param(lambda s: _decision(s, field=None), id="field-not-text"),
])
def test_decision_refusals(tmp_path, make):
    h, short = _harness(tmp_path)
    r = h.post("/decision", make(short))
    assert r.status == 400
    assert isinstance(r.json()["error"], str)
    assert DecisionStore(tmp_path / "decisions.json").stations() == []


@pytest.mark.parametrize(("failure", "error"), [
    pytest.param(OSError("disco cheio"), "Não foi possível gravar a decisão: disco cheio",
                 id="cannot-write"),
    # Anything else used to escape the route and drop the connection.
    pytest.param(RuntimeError("estado inesperado"), "erro interno: estado inesperado",
                 id="anything-else"),
])
def test_a_store_that_fails_answers_500(tmp_path, monkeypatch, failure, error):
    store = DecisionStore(tmp_path / "decisions.json")

    def refuse(*a, **kw):
        raise failure

    monkeypatch.setattr(store, "decide", refuse)
    h = build(build_settings_compare_handler, tmp_path, decisions=store)
    info = fake_rdb(tmp_path, {"QPC1_TR1": {"SET_S1.TXT": _S1},
                               "QPC1_TR2": {"SET_S1.TXT": _S1_OTHER}},
                    models={"QPC1_TR1": "SEL-411L-A", "QPC1_TR2": "SEL-411L-A"})
    h.add_rdb(info)
    r = h.post("/decision", _decision(info.sha256[:12]))
    assert r.status == 500
    assert r.json()["error"] == error
