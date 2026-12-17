"""Which address the "Comparar com relé online" panel comes filled with.

The file's, when it has one worth having. In the station this was measured on,
18 of the RDB's 30 relays still carry the factory address, every one of them
the same: offered as it is, the panel would propose one wrong machine for all
18. The SCD has the real one for them.
"""

from __future__ import annotations

from pathlib import Path

from py61850.scl import SclDocument

from pacct.web.settings_compare import target as T

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
FACTORY = "192.168.1.2"
SCD = {"LT1_UPC1": ("192.0.2.34", "198.51.100.34"), "TR1_UPC1": ("192.0.2.50",)}


def test_the_files_own_address_wins_and_no_scd_is_opened():
    def scds():
        raise AssertionError("an SCD takes a second to parse and was not needed")
        yield
    t = T.choose("LT1_UPC1", "192.0.2.25", scds())
    assert (t.ip, t.source, t.options) == ("192.0.2.25", "arquivo", ())


def test_the_factory_address_is_replaced_by_the_scds():
    t = T.choose("LT1_UPC1_GraphicalLogic", FACTORY, [SCD])
    assert (t.ip, t.source, t.options) == (
        "192.0.2.34", "scd", ("192.0.2.34", "198.51.100.34"))
    assert t.file_ip == FACTORY


def test_no_address_in_the_file_is_the_same_as_the_factory_one():
    assert T.choose("tr1_upc1 TRAFO 1", "", [SCD]).ip == "192.0.2.50"


def test_the_ied_name_has_to_end_where_the_word_ends():
    t = T.choose("LT1_UPC10 LINHA", FACTORY, [SCD])
    assert (t.ip, t.source) == ("", "")


def test_two_ieds_that_fit_choose_neither():
    scd = {"LT1": ("192.0.2.1",), "LT1_UPC1": ("192.0.2.2",)}
    t = T.choose("LT1_UPC1 LINHA", FACTORY, [scd])
    assert (t.ip, t.source) == ("", "")


def test_an_exact_name_is_not_ambiguous():
    scd = {"LT1": ("192.0.2.1",), "LT1_UPC1": ("192.0.2.2",)}
    assert T.choose("LT1_UPC1", FACTORY, [scd]).ip == "192.0.2.2"


def test_the_next_scd_is_asked_when_the_first_does_not_name_the_relay():
    assert T.choose("LT1_UPC1", FACTORY, [{"OUTRO": ("192.0.2.9",)}, SCD]).ip == "192.0.2.34"


def test_an_scd_that_kept_the_factory_address_does_not_count():
    t = T.choose("LT1", FACTORY, [{"LT1": (FACTORY,)}])
    assert (t.ip, t.source) == ("", "")


def test_the_factory_address_without_an_scd_leaves_the_field_empty():
    t = T.choose("LT1_UPC1", FACTORY, [])
    assert (t.ip, t.source, t.file_ip) == ("", "", FACTORY)


def test_the_addresses_of_an_scd_come_with_every_access_point():
    doc = SclDocument.load(SAMPLES / "substation_demo.scd")
    found = T.scd_addresses(doc)
    first = doc.communication.ip_by_ied()
    assert found.keys() == {ied for ied, ip in first.items() if ip}
    assert all(ips[0] == first[ied] for ied, ips in found.items())


def test_emmsfs_is_read_from_the_ethernet_ports_file(tmp_path):
    line, feeder, silent = (tmp_path / n for n in ("411L", "751", "nada"))
    for d in (line, feeder, silent):
        d.mkdir()
    (line / "SET_P1.TXT").write_bytes(b'[P1]\r\nPROTO,"SEL"\r\n')
    (line / "SET_P5.TXT").write_bytes(b'[P5]\r\nEMMSFS,"N"\r\n')
    (feeder / "set_P1.txt").write_bytes(b'[P1]\r\nEMMSFS,"y"\r\n')
    assert [T.emmsfs_of(d) for d in (line, feeder, silent)] == ["N", "Y", ""]
