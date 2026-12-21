"""The Comparador de Ajustes' routes over files (`/online/` has a file of its own).

The comparator puts up to 7 relays of ONE family side by side and compares
with SELOGIC equivalence rather than a text diff. What is driven here is the
HTTP layer: the project listing that registers each RDB while listing (which
is what let `/select-rdb` go away entirely), the family gate on `/groups`, and
the refusals on `/diff`.
"""

from __future__ import annotations

from pacct.web.settings_compare import build_settings_compare_handler
from pacct.web.settings_compare.decisions import DecisionStore
from tests.web_harness import build, fake_rdb

_S1_411L = (b'[S1]\r\n'
            b'RELAYTYPE,"SEL-411L-A"\x1c\r\n'
            b'E21P,"1"\x1c\r\n'
            b'Z1P,"5.00"\x1c\r\n')
# Same family, one setting apart -- what the comparator exists to show.
_S1_411L_OTHER = _S1_411L.replace(b'Z1P,"5.00"', b'Z1P,"6.50"')
# A 7xx: a different family, which is the gate `/groups` enforces.
_SET_1_751 = (b'[1]\r\n'
              b'RELAYTYPE,"SEL-751-A"\x1c\r\n'
              b'E50P1,"1"\x1c\r\n')


def _harness(tmp_path):
    h = build(build_settings_compare_handler, tmp_path,
              decisions=DecisionStore(tmp_path / "decisions.json"))
    info = fake_rdb(
        tmp_path,
        {"QPC1_TR1": {"SET_S1.TXT": _S1_411L},
         "QPC1_TR2": {"SET_S1.TXT": _S1_411L_OTHER},
         "QPC1_ALIM": {"set_1.txt": _SET_1_751}},
        models={"QPC1_TR1": "SEL-411L-A", "QPC1_TR2": "SEL-411L-A",
                "QPC1_ALIM": "SEL-751-A"},
    )
    h.add_rdb(info)
    return h, info, info.sha256[:12]


def _ref(short, relay):
    return {"rdb_key": short, "relay_name": relay}


# -- pages ------------------------------------------------------------------

def test_the_page_comes_back_as_html(tmp_path):
    h, _, _ = _harness(tmp_path)
    r = h.get("/")
    assert r.status == 200
    assert r.headers["content-type"].startswith("text/html")


def test_settings_state_is_a_liveness_sentinel(tmp_path):
    h, _, _ = _harness(tmp_path)
    assert h.get("/settings-state").json() == {"ok": True}


def test_an_unknown_route_is_404(tmp_path):
    h, _, _ = _harness(tmp_path)
    assert h.get("/nao-existe").status == 404
    assert h.post("/nao-existe").status == 404


# -- state ------------------------------------------------------------------

def test_state_lists_the_projects_rdbs_with_their_relays(tmp_path):
    h, info, short = _harness(tmp_path)
    rdbs = h.get("/state").json()["rdbs"]
    assert [r["sha256"] for r in rdbs] == [info.sha256]
    names = {r["name"] for r in rdbs[0]["relays"]}
    assert names == {"QPC1_TR1", "QPC1_TR2", "QPC1_ALIM"}


def test_state_is_empty_for_a_visitor_with_no_files(tmp_path):
    h, _, _ = _harness(tmp_path)
    other, _ = h.sessions.resolve(None)
    assert h.get("/state", session=other).json() == {"rdbs": [], "stations": []}


def test_listing_registers_the_rdb_so_groups_needs_no_select_step(tmp_path):
    """There is no `/select-rdb` on this tool: `/state` registers each RDB
    into `st.rdbs` while listing, so a row click goes straight to `/groups`."""
    h, _, short = _harness(tmp_path)
    h.get("/state")
    r = h.post("/groups", {"relays": [_ref(short, "QPC1_TR1")]})
    assert r.status == 200


def test_groups_works_even_without_the_listing_first(tmp_path):
    """`_ensure_rdbs` is the safety net: a tab left open while the session
    lost its state must not answer "relé não encontrado" for a file that is
    right there in the library."""
    h, _, short = _harness(tmp_path)
    assert h.post("/groups", {"relays": [_ref(short, "QPC1_TR1")]}).status == 200


# -- groups: the family gate ------------------------------------------------

def test_groups_reports_the_family_and_its_catalogue(tmp_path):
    h, _, short = _harness(tmp_path)
    out = h.post("/groups", {"relays": [_ref(short, "QPC1_TR1")]}).json()
    assert out["family"] == "4xx"
    by_key = {g["key"]: g for g in out["groups"]}
    assert by_key["S1"]["file"] == "SET_S1.TXT"
    assert by_key["S1"]["present_in_all"] is True
    assert by_key["S2"]["present_in_any"] is False


def test_two_relays_of_one_family_are_accepted(tmp_path):
    h, _, short = _harness(tmp_path)
    out = h.post("/groups", {"relays": [_ref(short, "QPC1_TR1"),
                                        _ref(short, "QPC1_TR2")]}).json()
    assert out["family"] == "4xx"
    assert next(g for g in out["groups"] if g["key"] == "S1")["present_count"] == 2


def test_mixing_two_families_is_refused(tmp_path):
    """The comparator compares relays of ONE family; a 411L against a 751 has
    no common catalogue to lay side by side."""
    h, _, short = _harness(tmp_path)
    r = h.post("/groups", {"relays": [_ref(short, "QPC1_TR1"),
                                      _ref(short, "QPC1_ALIM")]})
    assert r.status == 400
    assert "familia" in r.json()["error"]


def test_a_relay_that_is_not_in_the_rdb_is_refused(tmp_path):
    h, _, short = _harness(tmp_path)
    r = h.post("/groups", {"relays": [_ref(short, "NAO_EXISTE")]})
    assert r.status == 400


def test_an_rdb_key_that_names_nothing_is_refused(tmp_path):
    h, _, _ = _harness(tmp_path)
    r = h.post("/groups", {"relays": [_ref("deadbeefdead", "QPC1_TR1")]})
    assert r.status == 400


def test_groups_with_no_relays_at_all_is_refused(tmp_path):
    h, _, _ = _harness(tmp_path)
    assert h.post("/groups", {"relays": []}).status == 400


def test_a_body_that_is_not_json_is_refused_as_such(tmp_path):
    h, _, _ = _harness(tmp_path)
    r = h.post("/groups", body=b"{nao e json")
    assert r.status == 400
    assert "JSON" in r.json()["error"]


# -- diff -------------------------------------------------------------------

def test_diff_puts_two_relays_side_by_side(tmp_path):
    h, _, short = _harness(tmp_path)
    r = h.post("/diff", {"relays": [_ref(short, "QPC1_TR1"),
                                    _ref(short, "QPC1_TR2")],
                         "groups": ["S1"]})
    assert r.status == 200
    assert "error" not in r.json()


def test_diff_with_a_bad_body_is_400_and_not_a_stack_trace(tmp_path):
    h, _, _ = _harness(tmp_path)
    assert h.post("/diff", body=b"nao e json").status == 400


def test_diff_of_a_relay_that_is_not_there_is_400(tmp_path):
    h, _, short = _harness(tmp_path)
    r = h.post("/diff", {"relays": [_ref(short, "NAO_EXISTE")],
                         "groups": ["S1"]})
    assert r.status == 400


# -- the SEL-2414 and SEL-2440 ----------------------------------------------
#
# Measured on two RDBs of one station, a design file and the as-left one from
# the field: each holds one SEL-2440 and one SEL-2414, none of the four owns a
# `.gle`, and `sellib.rdb` therefore hands back an `RdbInfo` whose `relays` is
# EMPTY for both files. The comparator listed nothing, and that was a second
# wall behind the first: `family_from_relaytype` answered None for both models.
# They come back as TWO families, `2414` and `2440`: a transformer monitor and
# an automation controller share a file layout and nothing they do.

def _setfile(relaytype: str, section: str, **kv: str) -> bytes:
    body = "".join(f'{k},"{v}"\x1c\r\n' for k, v in kv.items())
    return f"[INFO]\r\nRELAYTYPE={relaytype}\r\n[{section}]\r\n{body}".encode("latin-1")


def _logic_2440(rst01: str, set02: str) -> bytes:
    """`set_L.txt` lines taken from the two real SEL-2440s."""
    return _setfile("SEL-2440", "L", **{
        "SET01": "R_TRIG IN306 AND NOT LT01 # VF EM AUTOMATICO",
        "RST01": rst01,
        "SET02": set02,
        "SV02": "IN310 # MOTOR EM MARCHA",
        "SV02PU": "0.000",
    })


def _harness_24xx(tmp_path):
    h = build(build_settings_compare_handler, tmp_path,
              decisions=DecisionStore(tmp_path / "decisions.json"))
    keys = {}
    for fname, sha, names, logic in (
        ("TR01.rdb", "a" * 64, ("SEL-2440", "SEL 2414"),
         _logic_2440("LT01 AND F_TRIG IN308", "R_TRIG VB003 AND NOT LT02 #LIGA VF1")),
        ("CAMPO.rdb", "b" * 64, ("TR01 2440", "TR01 2414"),
         _logic_2440("LT01 AND F_TRIG IN306", "R_TRIG VB002 AND NOT LT02 #LIGA VF1")),
    ):
        r2440, r2414 = names
        info = fake_rdb(
            tmp_path,
            {r2440: {"set_L.txt": logic,
                     "set_R.txt": _setfile("SEL-2440", "R", SER1="IN201,IN202",
                                           ESERDEL="N", EALIAS="N")},
             r2414: {"set_L.txt": _setfile("SEL-2414", "L", SET01="PB01_PUL")}},
            name=fname, sha=sha,
            models={r2440: "SEL-2440", r2414: "SEL-2414"},
        )
        # What `sellib.rdb` really returns for these files: no `.gle`, so no
        # `RelayEntry`, so an empty list -- the settings are all on disk.
        info.relays = []
        h.add_rdb(info)
        keys[fname] = sha[:12]
    return h, keys["TR01.rdb"], keys["CAMPO.rdb"]


def test_a_24xx_without_a_gle_is_listed_as_comparable(tmp_path):
    """Fails if `/state` goes back to `RdbInfo.relays` (the four relays are
    not in it) or if the 24xx loses its family (they come back greyed out)."""
    h, _, _ = _harness_24xx(tmp_path)
    relays = {r["name"]: r for rdb in h.get("/state").json()["rdbs"]
              for r in rdb["relays"]}
    assert set(relays) == {"SEL-2440", "SEL 2414", "TR01 2440", "TR01 2414"}
    for r in relays.values():
        assert r["family"] == r["model"]
        assert r["is_relay"] is True
    assert relays["TR01 2440"]["family"] == "2440"
    assert relays["SEL 2414"]["family"] == "2414"


def test_two_2440s_from_two_files_get_the_2440_catalogue(tmp_path):
    h, a, b = _harness_24xx(tmp_path)
    out = h.post("/groups", {"relays": [_ref(a, "SEL-2440"),
                                        _ref(b, "TR01 2440")]}).json()
    assert out["family"] == "2440"
    by_key = {g["key"]: g for g in out["groups"]}
    assert by_key["L"]["present_in_all"] is True
    # The 2414's own classes are not offered on a 2440 at all.
    assert not {"F", "ACV", "NP", "HMI"} & set(by_key)


def test_two_2414s_from_two_files_get_the_2414_catalogue(tmp_path):
    h, a, b = _harness_24xx(tmp_path)
    out = h.post("/groups", {"relays": [_ref(a, "SEL 2414"),
                                        _ref(b, "TR01 2414")]}).json()
    assert out["family"] == "2414"
    by_key = {g["key"]: g for g in out["groups"]}
    assert by_key["L"]["present_in_all"] is True
    assert {"F", "ACV", "NP", "HMI"} <= set(by_key)


def test_a_2414_and_a_2440_are_not_compared_side_by_side(tmp_path):
    """Both RDBs hold one of each, and the useful comparison is 2414 with
    2414 and 2440 with 2440. Fails if the two models share a family again."""
    h, a, b = _harness_24xx(tmp_path)
    r = h.post("/groups", {"relays": [_ref(a, "SEL 2414"),
                                      _ref(b, "TR01 2440")]})
    assert r.status == 400
    assert "familia" in r.json()["error"]
    r = h.post("/diff", {"relays": [_ref(a, "SEL 2414"), _ref(b, "TR01 2440")],
                         "groups": ["L"]})
    assert r.status == 400


def test_the_diff_of_two_2440s_tells_a_renumbered_vb_from_a_real_change(tmp_path):
    """The point of the comparison, on the two lines that really differ
    between the design 2440 and the field one: LT02's SET moved from VB003 to
    VB002 (a renumbering, VB_DIFF), and LT01's RST watches another input
    (a different setting)."""
    h, a, b = _harness_24xx(tmp_path)
    r = h.post("/diff", {"relays": [_ref(a, "SEL-2440"), _ref(b, "TR01 2440")],
                         "groups": ["L"]})
    assert r.status == 200, r.text
    d = r.json()
    assert d["family"] == "2440" and d["dialect"] == "keyword"
    rows = {v["name"]: v for s in d["groups"][0]["sections"] for v in s["variables"]}
    assert rows["LT02"]["worst_verdict"] == "VB_DIFF"
    assert rows["LT01"]["worst_verdict"] == "DIFFERENT"
    assert rows["SV02"]["worst_verdict"] == "EQUAL"


def test_a_2440s_reports_tab_gets_the_7xx_sections(tmp_path):
    h, a, b = _harness_24xx(tmp_path)
    d = h.post("/diff", {"relays": [_ref(a, "SEL-2440"), _ref(b, "TR01 2440")],
                         "groups": ["R"]}).json()
    labels = [s["label"] for s in d["groups"][0]["sections"]]
    assert labels[:2] == ["SER Chatter Criteria", "SER Trigger Lists"]


def test_a_relay_name_that_is_not_a_directory_of_the_extraction_is_refused(tmp_path):
    """The relay name arrives in the request body and becomes a path. With
    `RdbInfo.relays` no longer the gate, the extraction's own directory
    listing is, and a name that climbs out of it names no relay."""
    h, a, _ = _harness_24xx(tmp_path)
    for name in ("../SEL-2440", "SEL-2440/../SEL 2414", "NAO_EXISTE"):
        r = h.post("/groups", {"relays": [_ref(a, name)]})
        assert r.status == 400, name


# -- where the JavaScript lives ---------------------------------------------
#
# Nothing in the suite runs JavaScript, and a page whose script never loads
# still answers 200 -- it just renders blank, because the whole body is one
# IIFE that ends in `loadState()` and mounts the picker on the way. These two
# assertions cover the one failure a route test can see: the tag and the file
# disagreeing about the path, after a rename or a file that did not ship.

def test_the_page_reaches_its_script_file():
    from pacct.paths import STATIC_DIR
    from pacct.web import settings_compare

    assert '<script src="/static/js/settings_compare/index.js">' in settings_compare.INDEX_HTML
    assert (STATIC_DIR / "js" / "settings_compare" / "index.js").is_file()


def test_the_page_carries_no_inline_script_body():
    from pacct.web import settings_compare

    assert "<script>" not in settings_compare.INDEX_HTML
