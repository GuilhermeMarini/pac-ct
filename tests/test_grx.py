"""SEL Grid `.grx` files in the project library and the Comparador de Ajustes.

The format itself -- reading the export into the RDB's own layout, keeping
the passwords off the disk, refusing a hostile path -- is `sellib.grx`'s, and
tested there. What is tested here is this app's half:

* a GRX is a kind of its OWN, so the three tools that write RDBs back through
  olefile and the GLV (which wants `.gle` files a GRX does not carry) never
  see one in their pickers;
* `/files/upload` takes it, and `/files/download` hands back the original;
* the Comparador lists it beside the RDBs and diffs a GRX relay against an
  RDB relay.

Every extraction runs the REAL `sellib.grx` code, with its cache pointed at
`tmp_path` instead of the process-wide `cache/rdb/`. The GRX is synthetic and
built here: a real export carries every device's password in clear text.
"""

from __future__ import annotations

import base64
import functools
import io
import json
import re
import zipfile
from pathlib import Path

import pytest
from sellib import grx as grx_loader

from pacct import library as filelib
from pacct.paths import STATIC_DIR
from pacct.web.files import handler as files_handler
from pacct.web.files.handler import build_files_handler
from pacct.web.settings_compare import build_settings_compare_handler
from pacct.web.settings_compare.decisions import DecisionStore
from pacct.web.settings_compare.handler import SOURCE_KINDS
from tests.web_harness import build, fake_rdb

FS = "\x1c"
SECRET = "S3nh4-Do-Rele"
PA = "QPC1_PA1_UPC1"
MU = "QMUB1_MU1"


def _settings(section: str, relaytype: str, **pairs: str) -> bytes:
    head = f"[INFO]\r\nRELAYTYPE={relaytype}\r\n[{section}]\r\n"
    body = "".join(f'{k},"{v}"{FS}\r\n' for k, v in pairs.items())
    return (head + body).encode("latin-1")


def _relay_zip(relay: str, relaytype: str, files: dict) -> bytes:
    """One working copy as Grid writes it: backslash separators, upper-case
    `Misc\\CFG.TXT`."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        base = f"{relay}\\Relays\\{relay}\\"
        z.writestr(base + "Misc\\CFG.TXT",
                   f"[INFO]\r\nRELAYTYPE={relaytype.replace('SEL-', '')}\r\n")
        for name, data in files.items():
            z.writestr(base + name, data)
    return buf.getvalue()


def _grx_bytes(ulcl: str = "52AA1 AND 52AB1") -> bytes:
    copies = [
        ("d-pa", PA, _relay_zip(PA, "SEL-487E-5", {
            "SET_S1.TXT": _settings("S1", "SEL-487E-5", ULCL1=ulcl)})),
        ("d-mu", MU, _relay_zip(MU, "SEL-401", {
            "SET_G1.TXT": _settings("G1", "SEL-401", RID=MU)})),
    ]
    inv = {
        "devices": [{"id": i, "name": n, "working_copy": {"id": i},
                     "passwords": [{"level": "ACC", "password": SECRET}]}
                    for i, n, _ in copies],
        "working_copies_content": [
            {"id": i, "settings_content": base64.b64encode(b).decode("ascii")}
            for i, _, b in copies],
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("inventory.json", json.dumps(inv))
    return buf.getvalue()


@pytest.fixture
def cache(tmp_path: Path, monkeypatch) -> Path:
    """Point every GRX extraction this app triggers at `tmp_path`.

    The routes call `grx_loader.process_upload_stream` without a
    `cache_root`, which means the process-wide cache; a test must not write
    there. Patching the module attribute keeps the REAL extractor running.
    """
    root = tmp_path / "rdb-cache"
    real = grx_loader.process_upload_stream
    monkeypatch.setattr(grx_loader, "process_upload_stream",
                        functools.partial(real, cache_root=root))
    return root


def _grx_entry(tmp_path: Path, data: bytes | None = None,
               name: str = "Sucuri_Grid.grx") -> filelib.FileEntry:
    data = data if data is not None else _grx_bytes()
    info = grx_loader.process_upload(data, name, cache_root=tmp_path / "rdb-cache")
    return filelib.FileEntry(
        sha256=info.sha256, kind=filelib.KIND_GRX, display_name=name,
        size=len(data), detail=f"{len(info.relays)} IED(s)", rdb=info,
    )


# -- the library -------------------------------------------------------------

class TestLibrary:

    def test_grx_is_its_own_kind(self):
        """Fails if `.grx` is folded into KIND_RDB: the VB Updater, the GLE
        Exporter and the DNP map write RDBs back through olefile, and would
        accept a ZIP only to fail at export time."""
        assert filelib.kind_for("Sub.grx") == filelib.KIND_GRX
        assert filelib.kind_for("SUB.GRX") == filelib.KIND_GRX
        assert filelib.KIND_GRX != filelib.KIND_RDB
        assert filelib.EXTENSIONS[".grx"] == filelib.KIND_GRX

    def test_a_grx_shares_the_rdb_ceiling(self):
        """It is extracted into the same cache, and a Grid export of a large
        substation is the RDB's size, not the SCD's."""
        assert filelib.max_bytes_for(filelib.KIND_GRX) == filelib.RDB_MAX_BYTES

    def test_an_rdb_picker_never_sees_a_grx(self, tmp_path):
        """Every tool but the Comparador asks `?kind=rdb`. Fails if `list`
        matches by prefix or ignores the filter for a multi-kind library."""
        lib = filelib.FileLibrary()
        lib.add(_grx_entry(tmp_path))
        rdb = fake_rdb(tmp_path, {"R1": {"SET_1.TXT": b""}})
        lib.add(filelib.FileEntry(sha256=rdb.sha256, kind=filelib.KIND_RDB,
                                  display_name="a.rdb", size=1, rdb=rdb))
        assert [e.kind for e in lib.list("rdb")] == ["rdb"]
        assert [e.kind for e in lib.list("grx")] == ["grx"]
        assert [e.kind for e in lib.list("rdb,grx")] == ["grx", "rdb"]
        assert len(lib.list()) == 2

    def test_kinds_reads_every_spelling(self):
        assert filelib.kinds("rdb,grx") == {"rdb", "grx"}
        assert filelib.kinds(" rdb , grx ,") == {"rdb", "grx"}
        assert filelib.kinds("scd") == {"scd"}
        assert filelib.kinds("") is None
        assert filelib.kinds(None) is None

    def test_a_grx_entry_serves_its_cached_original(self, tmp_path):
        """`file_path` is what `/files/download` serves. Fails if it only
        knows KIND_RDB: a GRX entry has no `path`, so it would answer None."""
        data = _grx_bytes()
        entry = _grx_entry(tmp_path, data)
        assert entry.file_path() is not None
        assert entry.file_path().name == "source.grx"
        assert entry.file_path().read_bytes() == data


# -- /files/ -----------------------------------------------------------------

def _upload(h, data: bytes, filename: str):
    return h.post("/upload", body=data,
                  headers={"X-Filename": filename,
                           "Content-Length": str(len(data))})


class TestFilesRoute:

    def test_uploading_a_grx_puts_it_in_the_library(self, tmp_path, cache):
        """Fails if `/upload` sends a `.grx` down the RDB path (olefile
        refuses it) or the SCD path (it is not XML)."""
        h = build(build_files_handler, tmp_path)
        r = _upload(h, _grx_bytes(), "Subestação_Grid.grx")
        assert r.status == 200, r.text
        entry = r.json()["entry"]
        assert entry["kind"] == "grx"
        assert entry["name"] == "Subestação_Grid.grx"
        assert entry["detail"] == "2 IED(s)"
        with h.session.lock:
            stored = h.library().get(entry["sha256"])
        assert stored.rdb is not None
        assert stored.path is None          # its bytes live in the cache
        assert (cache / entry["sha256"] / "source.grx").is_file()

    def test_the_upload_never_writes_the_inventory(self, tmp_path, cache):
        h = build(build_files_handler, tmp_path)
        sha = _upload(h, _grx_bytes(), "x.grx").json()["entry"]["sha256"]
        extracted = [p for p in (cache / sha / "extracted").rglob("*")
                     if p.is_file()]
        assert extracted
        for p in extracted:
            assert p.name.lower() != "inventory.json"
            assert SECRET.encode() not in p.read_bytes()

    def test_download_hands_back_the_grx_that_went_in(self, tmp_path, cache):
        h = build(build_files_handler, tmp_path)
        data = _grx_bytes()
        sha = _upload(h, data, "x.grx").json()["entry"]["sha256"]
        r = h.get(f"/download?sha256={sha}")
        assert r.status == 200
        assert r.body == data

    def test_a_broken_grx_is_the_users_file_not_a_500(self, tmp_path, cache):
        h = build(build_files_handler, tmp_path)
        r = _upload(h, b"nao sou zip" * 50, "x.grx")
        assert r.status == 400
        assert "GRX inválido" in r.json()["error"]
        with h.session.lock:
            assert h.library().list() == []

    def test_the_refusal_names_grx_among_the_accepted_types(self, tmp_path):
        r = _upload(build(build_files_handler, tmp_path), b"x", "planilha.xlsx")
        assert r.status == 400
        assert ".grx" in r.json()["error"]

    def test_the_page_hands_the_grx_extension_to_the_browser(self):
        """The Files page's type check reads the server's table through
        `PacPage.data()`; with `.grx` missing from it the browser would refuse
        the file before a byte is sent."""
        assert '".grx": "grx"' in files_handler.LIBRARY_HTML


# -- the Comparador de Ajustes -----------------------------------------------

def _compare_harness(tmp_path, rdb_ulcl: str = "52AA1 OR 52AB1"):
    h = build(build_settings_compare_handler, tmp_path,
              decisions=DecisionStore(tmp_path / "decisions.json"))
    g = _grx_entry(tmp_path)
    with h.session.lock:
        h.library().add(g)
    rdb = fake_rdb(tmp_path, {PA: {
        "SET_S1.TXT": _settings("S1", "SEL-487E-5", ULCL1=rdb_ulcl)}},
        name="Sucuri_QuickSet.rdb", models={PA: "487E-5"})
    h.add_rdb(rdb)
    return h, g.sha256[:12], rdb.sha256[:12]


class TestComparator:

    def test_state_lists_the_grx_beside_the_rdb(self, tmp_path):
        """Fails if `/state` goes back to `lib.list(KIND_RDB)`: the GRX would
        be in the project and missing from the only tool that reads it."""
        h, gkey, rkey = _compare_harness(tmp_path)
        rdbs = {r["key"]: r for r in h.get("/state").json()["rdbs"]}
        assert set(rdbs) == {gkey, rkey}
        assert rdbs[gkey]["kind"] == "grx"
        assert rdbs[rkey]["kind"] == "rdb"
        by_name = {r["name"]: r for r in rdbs[gkey]["relays"]}
        assert by_name[PA]["family"] == "4xx"

    def test_diff_puts_a_grx_relay_beside_an_rdb_relay(self, tmp_path):
        """The feature, end to end through the routes. Fails if either half
        does not normalise, or if a GRX relay cannot be resolved by key."""
        h, gkey, rkey = _compare_harness(tmp_path)
        r = h.post("/diff", {"relays": [
            {"rdb_key": gkey, "relay_name": PA},
            {"rdb_key": rkey, "relay_name": PA}], "groups": ["S1"]})
        assert r.status == 200, r.text
        d = r.json()
        assert "error" not in d
        assert {x["rdb_filename"] for x in d["relays"]} == {
            "Sucuri_Grid.grx", "Sucuri_QuickSet.rdb"}
        text = json.dumps(d)
        assert "52AA1 AND 52AB1" in text and "52AA1 OR 52AB1" in text

    def test_a_grx_key_resolves_without_listing_first(self, tmp_path):
        """`_ensure_rdbs` is what keeps a tab that lost its state working.
        Fails if it resolves with KIND_RDB only: the GRX is in the project
        and the comparator answers "rele nao encontrado"."""
        h, gkey, rkey = _compare_harness(tmp_path)
        # No GET /state first: `st.rdbs` is empty.
        r = h.post("/groups", {"relays": [
            {"rdb_key": gkey, "relay_name": PA},
            {"rdb_key": rkey, "relay_name": PA}]})
        assert r.status == 200, r.text
        assert "error" not in r.json()

    def test_the_page_asks_for_the_kinds_the_handler_resolves(self):
        """The picker's `kind:` and `SOURCE_KINDS` are two copies of one
        value. If they drift, a file is listed on screen and then answers
        "rele nao encontrado" when chosen -- or is never listed at all."""
        js = (STATIC_DIR / "js" / "settings_compare" / "index.js").read_text(
            encoding="utf-8")
        m = re.search(r"SelLibrary\.picker\('rdb-list',\s*\{\s*kind:\s*'([^']+)'", js)
        assert m, "the comparator's picker call moved"
        assert filelib.kinds(m.group(1)) == filelib.kinds(SOURCE_KINDS)
        assert filelib.kinds(SOURCE_KINDS) == {"rdb", "grx"}
