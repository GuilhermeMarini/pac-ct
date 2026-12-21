"""The Comparador de Ajustes' four `/online/` routes: one relay of a file,
read off the device.

Driven against `FakeFileRelay`, so the whole way through is real but for the
network: the reading runs on its own thread, writes its files into the
session, and its answer goes into the same `/diff` a second file would.
"""

from __future__ import annotations

import threading
import time

import pytest

from pacct.web.settings_compare import build_settings_compare_handler
from pacct.web.settings_compare.decisions import DecisionStore
from tests.fake_file_relay import relay_411l, settings_file
from tests.web_harness import build, fake_rdb

NAME = "LT1_UPC1 LT SÃO JOÃO"
IP = "192.0.2.25"
FACTORY = "192.168.1.2"

_FILE = {
    "SET_G1.TXT": b'[G1]\r\nRID,"LT1"\r\nNFREQ,"60"\r\n',
    "SET_L1.TXT": b'[L1]\r\nPLT01S,"TPA1"\r\nPLT01R,"NA"\r\n',
    "SET_L2.TXT": b'[L2]\r\nPLT01S,"TPB1 AND IN101"\r\n',
    "SET_P5.TXT": b'[P5]\r\nIPADDR,"192.0.2.25/24"\r\nEMMSFS,"N"\r\n',
}
_SCD = """<?xml version="1.0"?>
<SCL xmlns="http://www.iec.ch/61850/2003/SCL"><Communication><SubNetwork name="W1">
<ConnectedAP iedName="LT1_UPC1" apName="S1"><Address><P type="IP">{0}</P></Address></ConnectedAP>
</SubNetwork></Communication><IED name="LT1_UPC1" manufacturer="SEL"/></SCL>"""


class _Tool:
    def __init__(self, tmp_path, relay=None, files=None):
        self.relay = relay or relay_411l()
        self.h = build(build_settings_compare_handler, tmp_path, make_client=self._client,
                       decisions=DecisionStore(tmp_path / "decisions.json"))
        self.gate: threading.Event | None = None     # holds whoever goes to IP
        self.asked: list[str] = []
        info = fake_rdb(tmp_path, {NAME: files or _FILE, "RTAC": {}},
                        models={NAME: "SEL-411L", "RTAC": "SEL-2032"})
        self.h.add_rdb(info)
        self.ref = {"rdb_key": info.sha256[:12], "relay_name": NAME}

    def _client(self, ip, port):
        self.asked.append(ip)
        if self.gate is not None and ip == IP:
            assert self.gate.wait(5)
        return self.relay.client(ip, port)

    def start(self, *groups, **more):
        return self.h.post("/online/start", {**self.ref, "ip": IP, "groups": list(groups), **more})

    def status(self, reading_id, **kw):
        return self.h.get(f"/online/status?id={reading_id}", **kw)

    def read(self, *groups, **more) -> dict:
        return self.wait(self.start(*groups, **more).json()["id"])

    def wait(self, reading_id) -> dict:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            snap = self.status(reading_id).json()
            if snap["state"] != "running":
                return snap
            time.sleep(0.005)
        raise AssertionError("the reading never ended")


@pytest.fixture
def tool(tmp_path):
    return _Tool(tmp_path)


# -- which address to offer ----------------------------------------------------

def test_the_target_of_a_relay_with_an_address_of_its_own(tool):
    r = tool.h.post("/online/target", tool.ref)
    assert r.status == 200
    assert r.json() == {"ip": IP, "source": "arquivo", "options": [],
                        "file_ip": IP, "emmsfs": "N"}


def test_the_scd_is_parsed_once_per_file_and_only_when_needed(tmp_path, monkeypatch):
    from pacct.web.settings_compare import handler
    loads = []
    real = handler.SclDocument.load
    monkeypatch.setattr(handler.SclDocument, "load",
                        lambda path: loads.append(path) or real(path))
    scd = tmp_path / "p.scd"
    scd.write_text(_SCD.format("192.0.2.34"), encoding="utf-8")

    own = _Tool(tmp_path / "a")
    own.h.add_scd(scd)
    own.h.post("/online/target", own.ref)
    assert loads == []

    factory = _Tool(tmp_path / "b", files={
        **_FILE, "SET_P5.TXT": f'[P5]\r\nIPADDR,"{FACTORY}"\r\n'.encode()})
    factory.h.add_scd(scd)
    for _ in range(2):
        got = factory.h.post("/online/target", factory.ref).json()
        assert (got["ip"], got["source"], got["file_ip"]) == ("192.0.2.34", "scd", FACTORY)
    assert len(loads) == 1


def test_the_newest_scd_of_the_project_is_asked_first(tmp_path):
    t = _Tool(tmp_path, files={"SET_G1.TXT": _FILE["SET_G1.TXT"]})
    for i, ip in enumerate(("192.0.2.1", "192.0.2.2")):
        scd = tmp_path / f"{i}.scd"
        scd.write_text(_SCD.format(ip), encoding="utf-8")
        t.h.add_scd(scd, sha=str(i) * 64)
    assert t.h.post("/online/target", t.ref).json()["ip"] == "192.0.2.2"


def test_an_scd_that_cannot_be_read_leaves_the_field_empty(tmp_path):
    t = _Tool(tmp_path, files={"SET_G1.TXT": _FILE["SET_G1.TXT"]})
    broken = tmp_path / "b.scd"
    broken.write_bytes(b"isto nao e um SCD")
    t.h.add_scd(broken)
    r = t.h.post("/online/target", t.ref)
    assert (r.status, r.json()["ip"]) == (200, "")


# -- a reading -----------------------------------------------------------------

def test_starting_answers_at_once_with_an_id(tool):
    tool.gate = threading.Event()
    r = tool.start("L1")
    snap = tool.status(r.json()["id"]).json()
    tool.gate.set()
    assert r.status == 202
    assert (snap["state"], snap["stage"], snap["key"]) == ("running", "connect", None)


def test_a_finished_reading_is_a_source_for_the_diff(tool):
    snap = tool.read("L1", "L2")
    assert snap["state"] == "done" and snap["key"] == f"online-{snap['id']}"
    r = tool.h.post("/diff", {
        "relays": [tool.ref, {"rdb_key": snap["key"], "relay_name": NAME}],
        "groups": snap["read"]})
    diff = r.json()
    assert r.status == 200
    assert diff["relays"][0]["online"] is None
    assert diff["relays"][1]["online"]["ip"] == IP
    assert diff["relays"][1]["online"]["matches"] is True
    verdicts = {g["key"]: {v["name"]: v["worst_verdict"] for s in g["sections"]
                           for v in s["variables"]} for g in diff["groups"]}
    assert verdicts == {"L1": {"PLT01S": "EQUAL", "PLT01R": "EQUAL"},
                        "L2": {"PLT01S": "DIFFERENT"}}


def test_the_files_go_into_the_sessions_own_folder(tool):
    tool.read("L1")
    folder = tool.h.session.subdir("settings-compare-online")
    assert [p.name for p in folder.rglob("SET_L1.TXT")] == ["SET_L1.TXT"]


def test_reading_again_shows_what_changed_on_the_relay(tool):
    def value(snap):
        diff = tool.h.post("/diff", {
            "relays": [{"rdb_key": snap["key"], "relay_name": NAME}],
            "groups": ["L2"]}).json()
        return diff["groups"][0]["sections"][0]["variables"][0]["fields"][0]["cells"][0]["value"]
    first = tool.read("L2")
    assert value(first) == "TPB1"
    tool.relay.files["/SETTINGS/SET_L2.TXT"] = settings_file("L2", '"PLT01S","TPC1"')
    second = tool.read("L2")
    assert second["key"] != first["key"]
    assert value(second) == "TPC1"


def test_a_reading_that_failed_gives_no_source(tool):
    tool.relay.serves_files = False
    snap = tool.read("L1")
    assert (snap["state"], snap["key"]) == ("failed", None)


def test_an_incomplete_reading_gives_what_it_read(tool):
    tool.relay.refuses = {"/SETTINGS/SET_L2.TXT"}
    snap = tool.read("L1", "L2")
    assert (snap["state"], snap["read"]) == ("incomplete", ["L1"])
    assert snap["key"] == f"online-{snap['id']}"


def test_another_relay_is_only_read_when_accepted(tmp_path):
    t = _Tool(tmp_path, relay=relay_411l(rid="OUTRO"))
    asked = t.read("L1")
    assert (asked["state"], asked["key"]) == ("mismatch", None)
    assert t.read("L1", accept_mismatch="sim")["state"] == "mismatch"
    accepted = t.read("L1", accept_mismatch=True)
    assert (accepted["state"], accepted["matches"]) == ("done", False)


def test_the_online_source_never_shows_up_in_state(tool):
    tool.read("L1")
    assert [r["key"] for r in tool.h.get("/state").json()["rdbs"]] == [tool.ref["rdb_key"]]


# -- stopping ------------------------------------------------------------------

def test_cancel_stops_the_reading_and_says_how_it_ended(tool):
    tool.gate = threading.Event()
    reading_id = tool.start("L1").json()["id"]
    r = tool.h.post("/online/cancel", {"id": reading_id})
    tool.gate.set()
    assert (r.status, r.json()["state"]) == (200, "cancelled")
    assert tool.status(reading_id).json()["state"] == "cancelled"


def test_starting_again_cancels_the_reading_that_was_running(tool):
    tool.gate = threading.Event()
    first = tool.start("L1").json()["id"]
    second = tool.start("L1").json()["id"]
    states = [tool.status(i).json()["state"] for i in (first, second)]
    tool.gate.set()
    assert states == ["cancelled", "running"]


def test_the_relay_never_has_two_readings_of_one_session(tool):
    tool.gate = threading.Event()
    tool.start("L1")
    while not tool.asked:
        time.sleep(0.005)
    second = tool.start("L1").json()["id"]
    time.sleep(0.1)
    asked = list(tool.asked)
    tool.gate.set()
    assert asked == [IP]
    assert tool.wait(second)["state"] == "done"


def test_a_reading_of_another_address_does_not_wait(tool):
    """The first one went to a wrong IP and will hang until it times out."""
    tool.gate = threading.Event()
    tool.start("L1")
    assert tool.read("L1", ip="192.0.2.99")["state"] == "done"
    tool.gate.set()


# -- refusals ------------------------------------------------------------------

@pytest.mark.parametrize("change, error", [
    ({"ip": "10.0.0"}, "IP inválido"),
    ({"ip": "relay.local"}, "IP inválido"),
    ({"ip": None}, "IP inválido"),
    ({"groups": []}, "Escolha pelo menos um grupo"),
    ({"groups": ["ZZ"]}, "Escolha pelo menos um grupo"),
    ({"groups": "L1"}, "Escolha pelo menos um grupo"),
    ({"relay_name": "../../etc"}, "IED não encontrado"),
    ({"relay_name": "RTAC"}, "IED não encontrado"),
    ({"rdb_key": "nao-existe"}, "IED não encontrado"),
])
def test_a_reading_is_refused_before_it_starts(tool, change, error):
    r = tool.h.post("/online/start", {**tool.ref, "ip": IP, "groups": ["L1"], **change})
    assert (r.status, r.json()) == (400, {"error": error})
    assert tool.relay.connects == 0


def test_a_relay_read_online_is_not_a_file_to_read_online(tool):
    key = tool.read("L1")["key"]
    r = tool.h.post("/online/start", {
        "rdb_key": key, "relay_name": NAME, "ip": IP, "groups": ["L1"]})
    assert (r.status, r.json()) == (400, {"error": "IED não encontrado"})


@pytest.mark.parametrize("route, status", [
    ("/online/target", 400), ("/online/start", 400), ("/online/cancel", 404)])
@pytest.mark.parametrize("body", [b"", b"{", b"[1, 2]", b'{"rdb_key": ["x"], "id": ["x"]}'])
def test_a_malformed_body_gets_an_answer(tool, route, status, body):
    r = tool.h.post(route, body)
    assert r.status == status and r.json()["error"]


def test_another_visitors_reading_does_not_exist(tool):
    reading_id = tool.read("L1")["id"]
    other, _ = tool.h.sessions.resolve(None)
    assert tool.status(reading_id, session=other).status == 404
    assert tool.h.post("/online/cancel", {"id": reading_id}, session=other).status == 404
    assert tool.status("nao-existe").status == 404
    assert tool.h.get("/online/status").status == 404


def test_another_relay_read_online_cannot_be_decided(tmp_path):
    t = _Tool(tmp_path, relay=relay_411l(rid="OUTRO"))
    snap = t.read("L2", accept_mismatch=True)
    assert snap["state"] == "done" and snap["matches"] is False
    relays = [t.ref, {"rdb_key": snap["key"], "relay_name": NAME}]
    diff = t.h.post("/diff", {"relays": relays, "groups": ["L2"],
                              "station": "SE Teste"}).json()
    variable = diff["groups"][0]["sections"][0]["variables"][0]
    assert variable["name"] == "PLT01S"
    r = t.h.post("/decision", {"station": "SE Teste", "relays": relays,
                               "group": "L2", "variable": "PLT01S",
                               "field": variable["fields"][0]["name"],
                               "decision": "approved"})
    assert r.status == 400
