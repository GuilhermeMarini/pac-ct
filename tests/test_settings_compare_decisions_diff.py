"""What the diff says about the decisions already taken, and `state.decide`.

The page draws what the server decides: every field of `/diff` says whether it
was approved or rejected, which of its cells were reviewed before, and whether
it can be decided at all. A row nobody could have reviewed -- the reading of a
different relay, a setting missing only because the relay did not read that
group whole -- is never decidable, because a decision there would record
something nobody looked at.
"""

from __future__ import annotations

import threading

import pytest
from sellib.selogic.model import normalize_relay

from pacct.web.settings_compare import model, state
from pacct.web.settings_compare.decisions import APPROVED, REJECTED, DecisionStore
from tests.web_harness import fake_rdb


def _s1(z: str) -> bytes:
    return ('[S1]\r\nRELAYTYPE,"SEL-411L-A"\x1c\r\nE21P,"1"\x1c\r\n'
            f'Z1P,"{z}"\x1c\r\n').encode()


def _project(tmp_path, values: dict[str, str] | None = None):
    """Relays A, B and C of one RDB, one `Z1P` apart."""
    values = values or {"A": "5.00", "B": "6.50", "C": "7.00"}
    info = fake_rdb(tmp_path, {n: {"SET_S1.TXT": _s1(z)} for n, z in values.items()},
                    models=dict.fromkeys(values, "SEL-411L-A"))
    st, lock = state.SettingsCompareState(), threading.Lock()
    short = info.sha256[:12]
    st.rdbs[short] = info
    return st, lock, short


def _refs(short: str, *names: str) -> list[dict]:
    return [{"rdb_key": short, "relay_name": n} for n in names]


def _diff(st, lock, refs, store, station="SE Teste", group="S1") -> dict:
    return state.compute_diff_payload(st, lock, refs, [group], decisions=store,
                                      station=station)


def _decide(st, lock, store, refs, decision, *, station="SE Teste", group="S1",
            variable="Z1P", field="value") -> dict:
    return state.decide(st, lock, store, station=station, relay_refs=refs, group=group,
                        variable=variable, field=field, decision=decision)


def _variables(payload: dict) -> dict[str, dict]:
    return {v["name"]: v for g in payload["groups"] for s in g["sections"]
            for v in s["variables"]}


def _field(payload: dict, variable: str, field: str = "value") -> dict:
    return next(f for f in _variables(payload)[variable]["fields"] if f["name"] == field)


def _all_fields(payload: dict) -> list[dict]:
    return [f for v in _variables(payload).values() for f in v["fields"]]


@pytest.fixture
def store(tmp_path):
    return DecisionStore(tmp_path / "d.json")


# -- online sources, built as test_settings_compare_online_diff does -----------

_S1_FILE = {"SET_S1.TXT": b'[S1]\r\nCTRW,"240"\r\n87TAPCC,"5.00"\r\n'}
_S1_RELAY = {"SET_S1.TXT": b'[S1]\r\n"CTRW",240\r\n"LL",100.00\r\n'}


def _online(tmp_path, sides: list[dict[str, bytes]], model_name: str = "SEL-411L", *,
            matches: bool = True, whole: tuple[str, ...] = ()):
    """One relay as each of `sides` has it, the last side read online, with
    `whole` the groups that reading got whole."""
    st, lock, refs = state.SettingsCompareState(), threading.Lock(), []
    for i, files in enumerate(sides):
        info = fake_rdb(tmp_path / str(i), {"LT1": files}, sha=str(i) * 64,
                        models={"LT1": model_name})
        key = info.sha256[:12]
        if i == len(sides) - 1:
            key = "online-abc"
            state.register_online(st, lock, key, info.extract_dir, state.OnlineSource(
                ip="192.0.2.25", read_at="14:32", model="411L", rid="LT1",
                matches=matches, whole=whole))
        else:
            st.rdbs[key] = info
        refs.append({"rdb_key": key, "relay_name": "LT1"})
    return st, lock, refs


def _l1_751(sv01: str, pickup: str) -> dict[str, bytes]:
    return {"set_L1.txt": (f'[L1]\r\nSV01,"{sv01}"\r\nSV01PU,"{pickup}"\r\n'
                           'SV01DO,"0.00"\r\n').encode()}


# -- no station, no decision -----------------------------------------------------

def test_without_a_station_nothing_is_decidable(tmp_path, store):
    st, lock, short = _project(tmp_path)
    payload = _diff(st, lock, _refs(short, "A", "B"), store, station="  ")
    fields = _all_fields(payload)
    assert fields
    assert all(f["decidable"] is False for f in fields)
    assert all(f["review"] is None and f["reviewed"] == [] for f in fields)
    assert payload["station"] is None


def test_without_a_store_nothing_is_decidable(tmp_path):
    """Until the route hands one over, a diff reads no decisions file at all."""
    st, lock, short = _project(tmp_path)
    payload = state.compute_diff_payload(st, lock, _refs(short, "A", "B"), ["S1"],
                                         station="SE Teste")
    fields = _all_fields(payload)
    assert all(f["decidable"] is False for f in fields)
    assert all(f["review"] is None and f["reviewed"] == [] for f in fields)


def test_status_is_the_worst_verdict_when_nothing_was_decided(tmp_path, store):
    st, lock, short = _project(tmp_path, {"A": "5.00", "B": "6.50"})
    payloads = [_diff(st, lock, _refs(short, "A", "B"), store)]
    # And with the device on one side, where the one-sided rule applies.
    st, lock, refs = _online(tmp_path / "s1", [_S1_FILE, _S1_RELAY])
    payloads.append(_diff(st, lock, refs, store))
    st, lock, refs = _online(tmp_path / "l1", [
        _l1_751("IN101", "0.00"),
        {"set_L1.txt": b'[L1]\r\nSV01,"IN102"\r\nSV01DO,"0.00"\r\n'}], "SEL-751")
    payloads.append(_diff(st, lock, refs, store, group="L1"))

    statuses = {(v["name"], v["status"], v["worst_verdict"])
                for p in payloads for v in _variables(p).values()}
    assert {s for _, s, _ in statuses} >= {"EQUAL", "DIFFERENT", "ONLY_FILE", "ONLY_ONLINE"}
    assert all(s == w for _, s, w in statuses)


def test_only_a_differing_field_is_decidable(tmp_path, store):
    st, lock, short = _project(tmp_path)
    payload = _diff(st, lock, _refs(short, "A", "B"), store)
    assert _field(payload, "Z1P")["decidable"] is True
    assert _field(payload, "E21P")["decidable"] is False


# -- deciding --------------------------------------------------------------------

def test_approving_shows_approved_here_and_after_a_new_diff(tmp_path, store):
    st, lock, short = _project(tmp_path)
    refs = _refs(short, "A", "B")
    var = _decide(st, lock, store, refs, APPROVED)["variable"]
    assert var["name"] == "Z1P"
    assert var["status"] == "APPROVED"
    assert var["fields"][0]["review"] == "approved"

    payload = _diff(st, lock, refs, store)
    assert _variables(payload)["Z1P"]["status"] == "APPROVED"
    assert _field(payload, "Z1P")["review"] == "approved"
    assert payload["station"] == "SE Teste"


def test_a_third_relay_reopens_the_row_and_marks_the_reviewed_cells(tmp_path, store):
    st, lock, short = _project(tmp_path)
    _decide(st, lock, store, _refs(short, "A", "B"), APPROVED)
    payload = _diff(st, lock, _refs(short, "A", "B", "C"), store)
    field = _field(payload, "Z1P")
    assert field["review"] is None
    assert field["reviewed"] == [f"{short}|A", f"{short}|B"]
    assert _variables(payload)["Z1P"]["status"] == "DIFFERENT"


def test_a_rejection_survives_a_third_relay(tmp_path, store):
    st, lock, short = _project(tmp_path)
    _decide(st, lock, store, _refs(short, "A", "B"), REJECTED)
    payload = _diff(st, lock, _refs(short, "A", "B", "C"), store)
    assert _variables(payload)["Z1P"]["status"] == "REJECTED"


def test_another_station_starts_fresh(tmp_path, store):
    st, lock, short = _project(tmp_path)
    refs = _refs(short, "A", "B")
    _decide(st, lock, store, refs, APPROVED, station="SE Teste")
    assert _variables(_diff(st, lock, refs, store, station="SE Outra"))["Z1P"]["status"] == "DIFFERENT"
    assert _variables(_diff(st, lock, refs, store, station=" se  TESTE "))["Z1P"]["status"] == "APPROVED"


def test_a_variable_is_approved_only_when_all_its_differing_fields_are(tmp_path, store):
    info = fake_rdb(tmp_path, {"A": _l1_751("IN101", "0.00"), "B": _l1_751("IN102", "5.00")},
                    models={"A": "SEL-751", "B": "SEL-751"})
    st, lock, short = state.SettingsCompareState(), threading.Lock(), info.sha256[:12]
    st.rdbs[short] = info
    refs = _refs(short, "A", "B")

    def status_after(field: str, decision: str) -> str:
        var = _decide(st, lock, store, refs, decision, group="L1", variable="SV01",
                      field=field)["variable"]
        assert var["status"] == _variables(_diff(st, lock, refs, store, group="L1"))["SV01"]["status"]
        return var["status"]

    assert status_after("input", APPROVED) == "DIFFERENT"
    assert status_after("pickup", APPROVED) == "APPROVED"
    assert status_after("pickup", REJECTED) == "REJECTED"


# -- rows nobody could have reviewed ----------------------------------------------

def test_a_mismatched_online_reading_allows_no_decision(tmp_path, store):
    st, lock, refs = _online(tmp_path, [_S1_FILE, _S1_RELAY], matches=False)
    payload = _diff(st, lock, refs, store)
    assert all(f["decidable"] is False for f in _all_fields(payload))
    result = _decide(st, lock, store, refs, APPROVED, variable="LL")
    assert result == {"error": "esta linha não pode ser decidida"}
    assert store.stations() == []


def test_an_only_file_row_is_decidable_in_a_group_read_whole(tmp_path, store):
    """Read whole, the relay lacking the setting is a fact worth a decision."""
    st, lock, refs = _online(tmp_path, [_S1_FILE, _S1_RELAY], whole=("S1",))
    payload = _diff(st, lock, refs, store)
    assert _field(payload, "87TAPCC")["verdict"] == "ONLY_FILE"
    assert _field(payload, "87TAPCC")["decidable"] is True
    var = _decide(st, lock, store, refs, APPROVED, variable="87TAPCC")["variable"]
    assert var["status"] == "APPROVED"


_S2_FILE = {"SET_S2.TXT": b'[S2]\r\nCTRW,"240"\r\n87TAPCC,"5.00"\r\n'}


@pytest.mark.parametrize(("whole", "group"), [
    # Read with lines it could not make out, refused, or never finished.
    pytest.param((), "S1", id="S1-read-but-not-whole"),
    # Absent on the relay, never asked for, or still waiting its turn: the
    # device side has no S2 at all, so every row of it is ONLY_FILE.
    pytest.param(("S1",), "S2", id="S2-never-read"),
])
def test_an_only_file_row_is_not_decidable_in_a_group_not_read_whole(
        tmp_path, store, whole, group):
    """A gap in the reading is not the relay lacking the setting: approving it
    would record "this relay may lack 87TAPCC" as reviewed."""
    st, lock, refs = _online(tmp_path, [{**_S1_FILE, **_S2_FILE}, _S1_RELAY], whole=whole)
    payload = _diff(st, lock, refs, store, group=group)
    assert _field(payload, "87TAPCC")["verdict"] == "ONLY_FILE"
    assert all(f["decidable"] is False for f in _all_fields(payload)
               if f["verdict"] == "ONLY_FILE")
    assert _decide(st, lock, store, refs, APPROVED, group=group, variable="87TAPCC") == {
        "error": "esta linha não pode ser decidida"}
    assert store.stations() == []


def test_a_row_both_sides_have_stays_decidable_in_a_group_not_read_whole(tmp_path, store):
    """What the relay did send is a fact, read whole or not."""
    st, lock, refs = _online(tmp_path, [_S1_FILE, _S1_RELAY], whole=())
    payload = _diff(st, lock, refs, store)
    assert _field(payload, "LL")["verdict"] == "ONLY_ONLINE"
    assert _field(payload, "LL")["decidable"] is True
    assert _decide(st, lock, store, refs, APPROVED, variable="LL")["variable"]["status"] == "APPROVED"


@pytest.mark.parametrize(("change", "error"), [
    ({"station": "   "}, "Informe a subestação"),
    ({"decision": "sim"}, "decisão inválida"),
    ({"refs": ["A", "NAO_HA"]}, "rele nao encontrado"),
    ({"variable": "NAO_HA"}, "variável não encontrada"),
    ({"field": "nao_ha"}, "campo não encontrado"),
    ({"variable": "E21P"}, "nada a decidir"),
])
def test_decide_refuses_what_it_cannot_record(tmp_path, store, change, error):
    st, lock, short = _project(tmp_path)
    args = {"station": "SE Teste", "decision": APPROVED, "variable": "Z1P",
            "field": "value", "refs": ["A", "B"], **change}
    result = state.decide(st, lock, store, station=args["station"],
                          relay_refs=_refs(short, *args["refs"]), group="S1",
                          variable=args["variable"], field=args["field"],
                          decision=args["decision"])
    assert set(result) == {"error"}
    assert result["error"].startswith(error)
    assert store.stations() == []


# -- the pieces underneath --------------------------------------------------------

class _StubReading:
    id = "abc123"

    def __init__(self, extract_dir):
        self.extract_dir = extract_dir

    def snapshot(self) -> dict:
        return {
            "state": "done", "ip": "192.0.2.25", "read_at": "14:32",
            "found": {"model": "411L", "rid": "LT1"}, "matches": True,
            "rows": [{"key": "S1", "state": "ok", "note": "1 linha não reconhecida"},
                     {"key": "S2", "state": "ok", "note": ""},
                     {"key": "S3", "state": "bad", "note": "o relé recusou: x"},
                     {"key": "S4", "state": "absent", "note": "o relé não tem este arquivo"},
                     {"key": "S5", "state": "run", "note": ""},
                     {"key": "S6", "state": "wait", "note": ""}],
        }


def test_reading_status_names_only_the_groups_read_whole(tmp_path):
    st, lock = state.SettingsCompareState(), threading.Lock()
    status = state.reading_status(st, lock, _StubReading(tmp_path))
    assert st.online[status["key"]].whole == ("S2",)


def test_collect_variables_can_build_just_one(tmp_path):
    info = fake_rdb(tmp_path, {"A": {"SET_S1.TXT": _s1("5.00")}},
                    models={"A": "SEL-411L-A"})
    models = [("k|A", normalize_relay(info.extract_dir / "Relays" / "A", "4xx",
                                      relay_name="A"))]
    assert len(model.collect_variables(models, "S1")) > 1
    assert [v.name for v in model.collect_variables(models, "S1", only="Z1P")] == ["Z1P"]
    assert model.collect_variables(models, "S1", only="NAO_HA") == []
