"""The SCD's IEDs as the selection screen offers them, and the match it
pre-selects.

One rule, used twice: the selection screen asks it which IED to pre-select on
each relay's row, and `vb_source.read` asks it again for a diagram opened with
nothing selected. If the two ever disagreed, the row would name one relay and
the diagram would draw another.
"""

from __future__ import annotations

from pacct.web.glv import scd_ieds
from tests import gle_fixtures as fx

_A = "QPC4_TR01_UPC1"
_B = "QPC4_TR01_UPC2"
_SCD = fx.scd(fx.ied(_A), fx.ied(_B), ips={_A: "192.0.2.30", _B: "192.0.2.31"})


def _read(tmp_path, data: bytes = _SCD):
    p = tmp_path / "projeto.scd"
    p.write_bytes(data)
    return scd_ieds.read(p)


def test_every_ied_is_listed_with_its_address_and_type(tmp_path):
    """Name alone is what the two files disagree about; the address and the
    type are what lets somebody recognise the relay in the list."""
    assert [i.to_dict() for i in _read(tmp_path)] == [
        {"name": _A, "ip": "192.0.2.30", "type": "SEL-411L"},
        {"name": _B, "ip": "192.0.2.31", "type": "SEL-411L"},
    ]


def test_an_ied_without_an_address_is_still_offered(tmp_path):
    """An SCD with no `<Communication>` block can match nothing by IP, which is
    exactly when the list has to be there to pick from."""
    ieds = _read(tmp_path, fx.scd(fx.ied(_A), fx.ied(_B)))
    assert [(i.name, i.ip) for i in ieds] == [(_A, ""), (_B, "")]


def test_an_unreadable_scd_is_none_and_not_an_empty_list(tmp_path):
    """"No IED in it" and "could not be read" send the user to different
    places."""
    assert _read(tmp_path, b"nao e' xml") is None


def test_the_address_wins_over_the_name(tmp_path):
    """The relay is called `_B` in the RDB and sits at `_A`'s address. The two
    files spell names differently all the time; an address is stated."""
    assert scd_ieds.match(_read(tmp_path), relay_name=_B,
                          ip="192.0.2.30") == (_A, "IP")


def test_the_name_matches_whatever_its_case_when_the_address_does_not(tmp_path):
    assert scd_ieds.match(_read(tmp_path), relay_name=_A.lower(),
                          ip="192.168.1.2") == (_A, "nome")


def test_no_match_picks_nothing(tmp_path):
    assert scd_ieds.match(_read(tmp_path), relay_name="QPC4_TR1_UPC1",
                          ip="192.168.1.2") == ("", "")


def test_a_lone_ied_is_not_a_match_by_itself(tmp_path):
    """A one-IED SCD beside a 27-relay RDB would otherwise pre-select the same
    IED on all 27 rows, and a pre-selected IED is final."""
    ieds = _read(tmp_path, fx.scd(fx.ied(_A), ips={_A: "192.0.2.30"}))
    assert scd_ieds.match(ieds, relay_name="OUTRO", ip="") == ("", "")


def test_an_ied_with_no_address_never_matches_a_relay_with_none(tmp_path):
    """Two blanks are not the same address."""
    ieds = _read(tmp_path, fx.scd(fx.ied(_A), fx.ied(_B)))
    assert scd_ieds.match(ieds, relay_name="OUTRO", ip="") == ("", "")
