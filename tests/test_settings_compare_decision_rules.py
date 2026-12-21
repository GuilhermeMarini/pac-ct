import pytest

from pacct.web.settings_compare.decisions import (
    APPROVED,
    REJECTED,
    Record,
    apply_decision,
    review_of,
    station_key,
)


def cells(**kv): return frozenset(kv.items())
def ok(**kv): return Record(APPROVED, cells(**kv))
def no(**kv): return Record(REJECTED, cells(**kv))

@pytest.mark.parametrize("saved, now, status, reviewed", [
    ([ok(A="x", B="y")], cells(A="x", B="y"), APPROVED, set()),
    ([ok(A="x", B="y")], cells(A="x", B="y", C="x"), None, {"A", "B"}),
    ([ok(A="x", B="y")], cells(A="x", B="y", C=None), None, {"A", "B"}),
    ([ok(A="x", B="y")], cells(A="x", B="w"), None, set()),
    ([ok(A="x", B="y", C="x")], cells(A="x", B="y"), APPROVED, set()),
    ([no(A="x", B="y")], cells(A="x", B="y", C="x"), REJECTED, set()),
    ([no(A="x", B="y", C="z")], cells(A="x", B="y"), None, set()),
    ([ok(A="x", B="y"), no(A="x", B="y")], cells(A="x", B="y"), REJECTED, set()),
    ([], cells(A="x", B="x", C="z"), None, set()),
])
def test_the_worked_cases_of_the_spec(saved, now, status, reviewed):
    r = review_of(saved, now)
    assert r.status == status
    assert {name for name, _ in r.reviewed} == reviewed

def test_file_and_device_share_a_name_online():
    row = frozenset({("X", "v1"), ("X", "v2")})
    assert review_of([Record(APPROVED, row)], row).status == APPROVED

def test_approving_a_pending_row_adds_one_record_and_keeps_the_smaller():
    out = apply_decision([ok(A="x", B="y")], cells(A="x", B="y", C="x"), APPROVED)
    assert set(out) == {ok(A="x", B="y"), ok(A="x", B="y", C="x")}

def test_rejecting_the_larger_row_leaves_the_smaller_approval():
    abc = cells(A="x", B="y", C="z")
    out = apply_decision(apply_decision([ok(A="x", B="y")], abc, APPROVED), abc, REJECTED)
    assert review_of(out, cells(A="x", B="y")).status == APPROVED
    assert review_of(out, abc).status == REJECTED

def test_undo_removes_only_the_governing_records():
    abc = cells(A="x", B="y", C="x")
    out = apply_decision(apply_decision([ok(A="x", B="y")], abc, APPROVED), abc, None)
    assert out == [ok(A="x", B="y")]

def test_undo_from_a_smaller_view_undoes_the_larger_review():
    out = apply_decision([], cells(A="x", B="y", C="x"), APPROVED)
    assert apply_decision(out, cells(A="x", B="y"), None) == []

def test_deciding_again_replaces_the_decision():
    out = apply_decision([ok(A="x", B="y")], cells(A="x", B="y"), REJECTED)
    assert out == [no(A="x", B="y")]

def test_the_order_of_clicks_does_not_matter():
    ab, abc = cells(A="x", B="y"), cells(A="x", B="y", C="z")
    one = apply_decision(apply_decision([], ab, APPROVED), abc, REJECTED)
    two = apply_decision(apply_decision([], abc, REJECTED), ab, APPROVED)
    assert set(one) == set(two)

def test_an_unknown_decision_is_refused():
    with pytest.raises(ValueError):
        apply_decision([], cells(A="x"), "maybe")

def test_station_names_ignore_case_and_spacing():
    assert station_key("  SE Quatro   Marcos ") == station_key("se quatro marcos") == "se quatro marcos"

def test_a_blank_station_is_no_station():
    assert station_key("   ") == station_key("") == ""
