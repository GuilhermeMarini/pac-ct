"""What the Comparador de Ajustes says when one of the sources is the relay.

Two things a relay read over MMS does that a QuickSet file never did to another
QuickSet file. It respells values it did not change -- `Auto` comes back as
`AUTO`, and a 751 rewrites `SC02 * 1.00` as `SC02 * 1.0000` -- and it sends
settings the file leaves out, and the reverse: 164 on a 411L, beside 24 that
differ. Painted as DIFERENTE and as one lump of FALTANTE, the few changes that
matter are lost among them.
"""

from __future__ import annotations

import threading

from pacct.web.settings_compare import state
from tests.web_harness import fake_rdb


def _payload(tmp_path, sides: list[dict[str, bytes]], group: str,
             model: str = "SEL-411L", online: bool = False) -> dict:
    """The diff of one relay as each of `sides` has it; with `online`, the last
    side is the device."""
    st, lock, refs = state.SettingsCompareState(), threading.Lock(), []
    for i, files in enumerate(sides):
        info = fake_rdb(tmp_path / str(i), {"LT1": files}, sha=str(i) * 64,
                        models={"LT1": model})
        key = info.sha256[:12]
        if online and i == len(sides) - 1:
            key = "online-abc"
            state.register_online(st, lock, key, info.extract_dir, state.OnlineSource(
                ip="192.0.2.25", read_at="14:32", model="411L", rid="LT1", matches=True))
        else:
            st.rdbs[key] = info
        refs.append({"rdb_key": key, "relay_name": "LT1"})
    return state.compute_diff_payload(st, lock, refs, [group])


def _variables(payload: dict) -> dict[str, dict]:
    return {v["name"]: v for g in payload["groups"] for s in g["sections"]
            for v in s["variables"]}


def _p5(value: str) -> dict[str, bytes]:
    return {"SET_P5.TXT": f'[P5]\r\nNETASPD,"{value}"\r\n'.encode()}


def _l1_751(equation: str) -> dict[str, bytes]:
    return {"set_L1.txt": f'[L1]\r\nMV01,"{equation}"\r\n'.encode()}


# -- the same value, spelled differently ---------------------------------------

def test_a_difference_only_in_letter_case_is_equivalent(tmp_path):
    row = _variables(_payload(tmp_path, [_p5("Auto"), _p5("AUTO")], "P5"))["NETASPD"]
    assert row["worst_verdict"] == "EQUIVALENT"
    assert row["fields"][0]["note"] == "só muda maiúscula/minúscula"


def test_a_third_relay_that_really_differs_wins_over_letter_case(tmp_path):
    sides = [_p5("Auto"), _p5("AUTO"), _p5("100M")]
    assert _variables(_payload(tmp_path, sides, "P5"))["NETASPD"]["worst_verdict"] == "DIFFERENT"


def _s1(value: str) -> dict[str, bytes]:
    return {"SET_S1.TXT": f'[S1]\r\n"LL",{value}\r\n'.encode()}


def test_a_number_with_other_decimals_is_equal(tmp_path):
    """`200.00` and `200` are one setting: nobody has to look at the row."""
    row = _variables(_payload(tmp_path, [_s1("200.00"), _s1("200")], "S1"))["LL"]
    assert row["worst_verdict"] == "EQUAL"
    assert row["fields"][0]["note"] is None


def test_a_number_that_is_only_close_is_not_equal(tmp_path):
    """Equal means the same number, not one within the rounding tolerance."""
    row = _variables(_payload(tmp_path, [_s1("1000000"), _s1("1000001")], "S1"))["LL"]
    assert row["worst_verdict"] != "EQUAL"


def test_numbers_with_other_decimals_in_an_equation_are_equal(tmp_path):
    sides = [_l1_751("SC02 * 1.00 + SC03 * 65000.00 # TEMPO"),
             _l1_751("SC02 * 1.0000 + SC03 * 65000 # TEMPO")]
    row = _variables(_payload(tmp_path, sides, "L1", "SEL-751"))["MV01"]
    assert row["worst_verdict"] == "EQUAL"
    assert row["fields"][0]["note"] is None


def test_an_equation_with_other_decimals_and_another_comment_says_so(tmp_path):
    sides = [_l1_751("SC02 * 1.00 # TEMPO"), _l1_751("SC02 * 1.0000 # ATRASO")]
    row = _variables(_payload(tmp_path, sides, "L1", "SEL-751"))["MV01"]
    assert row["worst_verdict"] == "EQUAL_LOGIC_DIFF_COMMENT"


def test_an_equation_with_another_number_is_still_different(tmp_path):
    sides = [_l1_751("SC02 * 1.00"), _l1_751("SC02 * 1.0100")]
    row = _variables(_payload(tmp_path, sides, "L1", "SEL-751"))["MV01"]
    assert row["worst_verdict"] == "DIFFERENT"


def test_an_ip_address_is_not_taken_for_a_number_with_decimals(tmp_path):
    """`10.50` and `10.5` inside an address are two different machines."""
    row = _variables(_payload(tmp_path, [_p5("192.0.10.50"), _p5("192.0.10.5")], "P5"))
    assert row["NETASPD"]["worst_verdict"] == "DIFFERENT"


def test_decimals_in_a_text_are_not_numbers(tmp_path):
    """Only an equation is calculated; in a label, 1.10 and 1.1 are two versions."""
    row = _variables(_payload(tmp_path, [_p5("VERSAO 1.10"), _p5("VERSAO 1.1")], "P5"))
    assert row["NETASPD"]["worst_verdict"] == "DIFFERENT"


# -- one side only -------------------------------------------------------------

_S1_FILE = {"SET_S1.TXT": b'[S1]\r\nCTRW,"240"\r\n87TAPCC,"5.00"\r\n'}
_S1_RELAY = {"SET_S1.TXT": b'[S1]\r\n"CTRW",240\r\n"LL",100.00\r\n'}


def test_a_setting_on_one_side_says_which_side_when_one_source_is_online(tmp_path):
    rows = _variables(_payload(tmp_path, [_S1_FILE, _S1_RELAY], "S1", online=True))
    assert {n: r["worst_verdict"] for n, r in rows.items()} == {
        "CTRW": "EQUAL", "87TAPCC": "ONLY_FILE", "LL": "ONLY_ONLINE"}
    assert {n: r["fields"][0]["verdict"] for n, r in rows.items()} == {
        "CTRW": "EQUAL", "87TAPCC": "ONLY_FILE", "LL": "ONLY_ONLINE"}
    # "presente em 1 de 2 reles" beside it would say the same thing twice.
    assert {r["fields"][0]["note"] for r in rows.values()} == {None}


def test_a_field_on_one_side_does_not_hide_another_that_differs(tmp_path):
    """One-sided settings stay out of a tab's number and have a filter of their
    own, so a timer counted as one of them takes its changed equation along."""
    sides = [{"set_L1.txt": b'[L1]\r\nSV01,"IN101"\r\nSV01PU,"0.00"\r\nSV01DO,"0.00"\r\n'},
             {"set_L1.txt": b'[L1]\r\nSV01,"IN102"\r\nSV01DO,"0.00"\r\n'}]
    row = _variables(_payload(tmp_path, sides, "L1", "SEL-751", online=True))["SV01"]
    assert {f["name"]: f["verdict"] for f in row["fields"]} == {
        "input": "DIFFERENT", "pickup": "ONLY_FILE", "dropout": "EQUAL"}
    assert row["worst_verdict"] == "DIFFERENT"

    sides[1] = {"set_L1.txt": b'[L1]\r\nSV01,"IN101"\r\nSV01DO,"0.00"\r\n'}
    row = _variables(_payload(tmp_path / "b", sides, "L1", "SEL-751", online=True))["SV01"]
    assert row["worst_verdict"] == "ONLY_FILE"


def test_between_files_a_one_sided_setting_is_still_missing(tmp_path):
    rows = _variables(_payload(tmp_path, [_S1_FILE, _S1_RELAY], "S1"))
    assert rows["LL"]["worst_verdict"] == "MISSING"
    assert rows["LL"]["fields"][0]["note"] == "presente em 1 de 2 reles"


def test_the_online_column_carries_where_and_when_it_was_read(tmp_path):
    relays = _payload(tmp_path, [_S1_FILE, _S1_RELAY], "S1", online=True)["relays"]
    assert relays[0]["online"] is None
    assert relays[1]["online"] == {"ip": "192.0.2.25", "read_at": "14:32",
                                   "model": "411L", "rid": "LT1", "matches": True,
                                   "partial": ()}
