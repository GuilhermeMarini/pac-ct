"""Reading one relay's settings files over MMS for the Comparador de Ajustes.

What is at stake is not the download but what the screen may say after it: a
reading that quietly lost a group, or came from the relay next door, turns into
a table that looks like a comparison and is not one. So most of these are about
how a reading ends, and the order -- who is this, before what does it say -- is
asserted on the calls the relay received.
"""

from __future__ import annotations

import threading

from py61850.errors import TransportError
from sellib.rdb import relay_meta
from sellib.selogic.catalog import groups_for_family

from pacct.web.settings_compare import online
from tests.fake_file_relay import (
    FakeFileRelay,
    no_answer,
    relay_411l,
    settings_file,
)
from tests.web_harness import fake_rdb

NAME = "LT1_UPC1 LT SÃO JOÃO"
IP = "192.0.2.25"
LT1 = online.Identity("411L", "4xx", "LT1")


def _groups(*keys: str, family="4xx"):
    return [g for g in groups_for_family(family) if g.key in keys]


def _reading(tmp_path, *keys: str, expected=LT1, accept=False, family="4xx", name=NAME):
    return online.Reading(ip=IP, relay_name=name, expected=expected,
                          groups=_groups(*keys, family=family),
                          dest=tmp_path / "online", accept_mismatch=accept)


def _run(tmp_path, relay, *keys: str, **kwargs):
    r = _reading(tmp_path, *keys, **kwargs)
    r.run(relay.client)
    return r, r.snapshot()


def _rows(snap) -> dict[str, dict]:
    return {row["key"]: row for row in snap["rows"]}


# -- a reading that works ------------------------------------------------------

def test_a_reading_lays_the_files_out_like_an_extracted_relay(tmp_path):
    relay = relay_411l()
    r, snap = _run(tmp_path, relay, "L1")
    assert (r.extract_dir / "Relays" / NAME / "SET_L1.TXT").read_bytes() == (
        relay.files["/SETTINGS/SET_L1.TXT"])
    assert relay_meta(r.extract_dir, NAME)[0] == "411L"
    assert snap["state"] == "done" and snap["matches"] is True and snap["read"] == ["L1"]
    assert snap["error"] is None
    assert relay.asked == [(IP, 102)]
    assert (relay.connects, relay.closes) == (1, 1)


def test_only_the_picked_files_the_index_and_the_identity_are_opened(tmp_path):
    relay = relay_411l()
    _run(tmp_path, relay, "L1")
    assert relay.opened == ["/CFG.TXT", "/SETTINGS/SET_G1.TXT", "/SETTINGS/SET_L1.TXT"]


def test_the_identity_file_is_not_read_twice_when_it_was_picked(tmp_path):
    relay = relay_411l()
    _, snap = _run(tmp_path, relay, "L1", "G1")
    assert relay.opened.count("/SETTINGS/SET_G1.TXT") == 1
    assert snap["read"] == ["L1", "G1"]


def test_without_cfg_txt_the_model_comes_from_the_identity_file(tmp_path):
    """And the names are matched whatever the case: the catalogue says
    `set_L1.txt` where a 751 lists `/SETTINGS/SET_L1.TXT`."""
    relay = FakeFileRelay({
        "/SETTINGS/SET_1.TXT": settings_file("1", 'RID,"AL1"', model="SEL-751"),
        "/SETTINGS/SET_L1.TXT": settings_file("L1", 'SV01,"TRIP"', model="SEL-751"),
    })
    r, snap = _run(tmp_path, relay, "L1", family="7xx",
                   expected=online.Identity("751", "7xx", "AL1"))
    assert snap["state"] == "done"
    assert relay_meta(r.extract_dir, NAME)[0] == "751"


def test_a_row_says_how_much_was_read(tmp_path):
    relay = relay_411l()
    _, snap = _run(tmp_path, relay, "L1")
    assert snap["rows"] == [{
        "key": "L1", "file": "SET_L1.TXT", "label": "Logica de Protecao 1", "state": "ok",
        "size": len(relay.files["/SETTINGS/SET_L1.TXT"]), "note": ""}]


# -- whose relay is this -------------------------------------------------------

def test_another_rid_stops_before_any_group_is_read(tmp_path):
    relay = relay_411l(rid="OUTRO")
    _, snap = _run(tmp_path, relay, "L1")
    assert (snap["state"], snap["can_accept"]) == ("mismatch", True)
    assert snap["expected"] == {"model": "411L", "rid": "LT1"}
    assert snap["found"] == {"model": "411L", "rid": "OUTRO"}
    assert "/SETTINGS/SET_L1.TXT" not in relay.opened
    assert relay.closes == 1


def test_an_accepted_mismatch_reads_on_and_says_so(tmp_path):
    _, snap = _run(tmp_path, relay_411l(rid="OUTRO"), "L1", accept=True)
    assert (snap["state"], snap["matches"]) == ("done", False)


def test_another_family_cannot_be_accepted(tmp_path):
    relay = FakeFileRelay({
        "/CFG.TXT": b"[INFO]\r\nRELAYTYPE=SEL-751\r\n",
        "/SETTINGS/SET_1.TXT": settings_file("1", 'RID,"LT1"', model="SEL-751"),
        "/SETTINGS/SET_L1.TXT": settings_file("L1", 'SV01,"TRIP"', model="SEL-751"),
    })
    _, snap = _run(tmp_path, relay, "L1", accept=True)
    assert (snap["state"], snap["can_accept"]) == ("mismatch", False)
    assert snap["found"] == {"model": "751", "rid": "LT1"}
    assert "/SETTINGS/SET_L1.TXT" not in relay.opened


def test_identity_ignores_case_and_outer_spaces(tmp_path):
    _, snap = _run(tmp_path, relay_411l(rid="lt1 "), "L1")
    assert (snap["state"], snap["matches"]) == ("done", True)


def test_two_blank_rids_do_not_prove_it_is_the_same_relay(tmp_path):
    _, snap = _run(tmp_path, relay_411l(rid=""), "L1",
                   expected=online.Identity("411L", "4xx", ""))
    assert (snap["state"], snap["matches"]) == ("mismatch", False)


def test_the_identity_in_the_file_is_read_by_the_same_rule(tmp_path):
    info = fake_rdb(tmp_path, {
        "LT1": {"SET_G1.TXT": b'[G1]\r\nRID,"LT1_UPC1"\r\n'},
        "TR1": {"set_1.txt": b'[1]\r\nDID,"TR01-2414"\r\n'},
        "RTAC": {},
    }, models={"LT1": "SEL-411L", "TR1": "SEL-2414", "RTAC": "SEL-2032"})
    assert online.identity_of(info.extract_dir, "LT1") == online.Identity("411L", "4xx", "LT1_UPC1")
    assert online.identity_of(info.extract_dir, "TR1") == online.Identity("2414", "2414", "TR01-2414")
    assert online.identity_of(info.extract_dir, "RTAC").rid == ""


# -- a reading that loses something --------------------------------------------

def test_a_refused_file_is_reported_and_the_others_go_on(tmp_path):
    relay = relay_411l()
    relay.refuses = {"/SETTINGS/SET_L2.TXT"}
    _, snap = _run(tmp_path, relay, "L1", "L2", "L3")
    rows = _rows(snap)
    assert rows["L2"]["state"] == "bad" and rows["L3"]["state"] == "ok"
    assert rows["L2"]["note"] == "o relé recusou: file/file-access-denied (invoke 5)"
    assert snap["state"] == "incomplete" and snap["read"] == ["L1", "L3"]


def test_a_group_the_relay_does_not_have_is_absent(tmp_path):
    _, snap = _run(tmp_path, relay_411l(), "L1", "L6")
    assert _rows(snap)["L6"] == {
        "key": "L6", "file": "SET_L6.TXT", "label": "Logica de Protecao 6",
        "state": "absent", "size": None, "note": "o relé não tem este arquivo"}
    assert snap["state"] == "done" and "L6" not in snap["read"]


def test_a_reading_with_no_group_to_show_for_it_failed(tmp_path):
    relay = relay_411l()
    relay.refuses = {"/SETTINGS/SET_L1.TXT"}
    _, snap = _run(tmp_path, relay, "L1", "L6")
    assert (snap["state"], snap["error"]["kind"]) == ("failed", "other")
    assert snap["error"]["text"] == "Nenhum dos 2 arquivos escolhidos pôde ser lido."


def test_a_file_with_no_setting_in_it_is_bad_not_empty(tmp_path):
    """A format nobody here has seen. Read as an empty group it would come out
    as every setting missing from the relay."""
    relay = relay_411l(SET_L1=b"<settings><PLT01S>TPA1</PLT01S></settings>")
    _, snap = _run(tmp_path, relay, "L1", "L2")
    assert _rows(snap)["L1"]["state"] == "bad"
    assert _rows(snap)["L1"]["note"] == "formato não reconhecido: nenhum ajuste lido"
    assert (snap["state"], snap["read"]) == ("incomplete", ["L2"])


def test_a_file_read_in_part_says_how_many_lines_were_not(tmp_path):
    """Each line skipped is a setting the table would show as missing from the
    relay, with nothing to say that it was there."""
    relay = relay_411l(SET_L2=settings_file(
        "L2", '"PLT01S","TPB1"', "PLT01R = NA", '"PLT 02S","B"'))
    rows = _rows(_run(tmp_path, relay, "L1", "L2")[1])
    assert (rows["L2"]["state"], rows["L2"]["note"]) == ("ok", "2 linhas não reconhecidas")
    assert rows["L1"]["note"] == ""


def test_a_connection_lost_midway_fails_the_whole_reading(tmp_path):
    relay = relay_411l()
    relay.fails["/SETTINGS/SET_L2.TXT"] = TransportError("connection closed by peer")
    _, snap = _run(tmp_path, relay, "L1", "L2", "L3")
    assert snap["state"] == "failed"
    assert snap["error"] == {
        "kind": "lost", "title": "A conexão com o relé caiu durante a leitura",
        "text": "Foram lidos 1 de 3 arquivos. Nada foi comparado."}
    assert "/SETTINGS/SET_L3.TXT" not in relay.opened
    assert relay.closes == 1


# -- a reading that never starts -----------------------------------------------

def test_services_off_names_the_setting(tmp_path):
    relay = relay_411l()
    relay.serves_files = False
    _, snap = _run(tmp_path, relay, "L1")
    assert (snap["state"], snap["error"]["kind"]) == ("failed", "services")
    assert snap["stage"] == "identify"    # it did connect
    assert "EMMSFS" in snap["error"]["text"]


def test_a_relay_without_settings_files_says_so(tmp_path):
    """The SEL-311C-1: it answers, it lists 51 files, and none is a setting."""
    relay = FakeFileRelay({"/CFG.XML": b"<x/>", "/SET_61850.CID": b"<SCL/>"})
    _, snap = _run(tmp_path, relay, "L1")
    assert (snap["state"], snap["error"]["kind"]) == ("failed", "no_settings")
    assert snap["stage"] == "identify"
    assert snap["error"]["title"] == "Este relé não entrega os ajustes por MMS"


def test_no_answer_names_the_address(tmp_path):
    relay = relay_411l()
    relay.connect_error = no_answer(IP)
    _, snap = _run(tmp_path, relay, "L1")
    assert (snap["state"], snap["stage"]) == ("failed", "connect")
    assert snap["error"]["kind"] == "unreachable"
    assert snap["error"]["title"] == "Sem conexão MMS com 192.0.2.25:102"


def test_something_else_on_port_102(tmp_path):
    relay = relay_411l()
    relay.connect_error = TransportError("expected CC(0xd0), got 0x80")
    _, snap = _run(tmp_path, relay, "L1")
    assert snap["error"]["kind"] == "refused"


def test_a_fault_of_our_own_ends_the_reading_too(tmp_path):
    """The thread has nobody above it: an exception that got out would leave
    the screen on "lendo" for ever."""
    relay = relay_411l()
    relay.fails["/SETTINGS/SET_L1.TXT"] = ValueError("algo inesperado")
    _, snap = _run(tmp_path, relay, "L1")
    assert snap["state"] == "failed"
    assert snap["error"] == {"kind": "other", "title": "O relé não pôde ser lido",
                             "text": "algo inesperado"}


# -- stopping ------------------------------------------------------------------

def test_cancel_stops_at_the_next_chunk_and_closes(tmp_path):
    relay = relay_411l()
    relay.chunk = 10
    r = _reading(tmp_path, "L1", "L2")
    seen = []

    def on_chunk(path, _got):
        if path.endswith("SET_L1.TXT"):
            seen.append(path)
            r.cancel()
    relay.on_chunk = on_chunk
    r.run(relay.client)
    assert r.snapshot()["state"] == "cancelled"
    assert len(seen) == 1 and "/SETTINGS/SET_L2.TXT" not in relay.opened
    assert relay.closes == 1


def test_cancel_before_the_relay_answers_is_not_undone_by_the_answer(tmp_path):
    relay = relay_411l()
    r = _reading(tmp_path, "L1")
    r.cancel()
    assert r.snapshot()["state"] == "cancelled"
    r.run(relay.client)
    assert r.snapshot()["state"] == "cancelled" and relay.opened == []


def test_a_reading_waits_for_the_one_it_replaced(tmp_path):
    """A relay takes few connections at a time: the old one is closed first."""
    relay, reached, go_on = relay_411l(), threading.Event(), threading.Event()
    open_at_connect = []

    def hold(path, _done):
        if not go_on.is_set():
            reached.set()
            go_on.wait(5)

    def client(ip, port):
        open_at_connect.append(relay.connects - relay.closes)
        return relay.client(ip, port)

    relay.on_chunk = hold
    old, new = _reading(tmp_path, "L1"), _reading(tmp_path, "L1")
    first = threading.Thread(target=old.run, args=(client,))
    first.start()
    assert reached.wait(5)
    old.cancel()
    second = threading.Thread(target=new.run, args=(client,), kwargs={"after": [old]})
    second.start()
    second.join(0.2)
    assert second.is_alive() and open_at_connect == [0]
    go_on.set()
    first.join(5)
    second.join(5)
    assert open_at_connect == [0, 0]
    assert new.snapshot()["state"] == "done"


def test_a_reading_cancelled_while_it_waits_never_connects(tmp_path):
    relay, old, new = relay_411l(), _reading(tmp_path, "L1"), _reading(tmp_path, "L1")
    waiting = threading.Thread(target=new.run, args=(relay.client,), kwargs={"after": [old]})
    waiting.start()
    new.cancel()
    waiting.join(5)
    assert not waiting.is_alive()
    assert relay.connects == 0


def test_cancel_after_the_end_changes_nothing(tmp_path):
    r, _ = _run(tmp_path, relay_411l(), "L1")
    r.cancel()
    assert r.snapshot()["state"] == "done"


# -- what the relay says is not a path -----------------------------------------

def test_a_path_from_the_relay_never_becomes_a_path_here(tmp_path):
    relay = relay_411l()
    relay.files["/SETTINGS/../../SET_L1.TXT"] = relay.files.pop("/SETTINGS/SET_L1.TXT")
    r, snap = _run(tmp_path, relay, "L1")
    assert snap["state"] == "done"
    written = {p.relative_to(tmp_path) for p in tmp_path.rglob("*") if p.is_file()}
    inside = r.extract_dir.relative_to(tmp_path) / "Relays" / NAME
    assert written == {inside / "SET_L1.TXT", inside / "SET_G1.TXT", inside / "Misc" / "Cfg.txt"}


def test_two_readings_never_share_a_folder(tmp_path):
    first, _ = _run(tmp_path, relay_411l(), "L1")
    second, _ = _run(tmp_path, relay_411l(), "L1")
    assert first.id != second.id and first.extract_dir != second.extract_dir


def test_a_snapshot_is_a_copy(tmp_path):
    r, snap = _run(tmp_path, relay_411l(), "L1")
    snap["rows"][0]["state"] = "bad"
    snap["read"].clear()
    assert r.snapshot()["rows"][0]["state"] == "ok" and r.snapshot()["read"] == ["L1"]
