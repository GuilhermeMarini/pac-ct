"""The decisions store: a JSON file shared by the whole server."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from pacct.web.settings_compare.decisions import (
    APPROVED,
    DecisionStore,
    Record,
)

KEY = ("se teste", "4xx", "S1", "Z1P", "value")
ROW = frozenset({("LT1_UPC1 LT SÃO JOÃO", 'TPA1 AND "X",1 # liga'), ("LT2", None)})


def test_a_missing_file_is_an_empty_store(tmp_path):
    path = tmp_path / "d.json"
    store = DecisionStore(path)
    assert store.records(KEY) == []
    assert store.stations() == []
    assert not path.exists()


def test_a_decision_survives_a_restart(tmp_path):
    path = tmp_path / "d.json"
    DecisionStore(path).decide(KEY, ROW, APPROVED, "SE Teste")
    again = DecisionStore(path)
    assert again.records(KEY) == [Record(APPROVED, ROW)]
    assert again.stations() == ["SE Teste"]


def test_decide_returns_the_new_review(tmp_path):
    path = tmp_path / "d.json"
    store = DecisionStore(path)
    assert store.decide(KEY, ROW, APPROVED, "SE Teste").status == APPROVED
    assert store.decide(KEY, ROW, None, "SE Teste").status is None
    assert DecisionStore(path).records(KEY) == []


def test_the_first_label_of_a_station_is_kept(tmp_path):
    store = DecisionStore(tmp_path / "d.json")
    store.decide(KEY, ROW, APPROVED, "SE Teste")
    store.decide(KEY, ROW, APPROVED, "se  TESTE")
    assert store.stations() == ["SE Teste"]


def _set_aside(path):
    return sorted(path.parent.glob(path.name + ".corrupt-*"))


def test_a_corrupt_file_is_set_aside_and_the_store_starts_empty(tmp_path):
    path = tmp_path / "d.json"
    path.write_text("{nao e json", encoding="utf-8")
    store = DecisionStore(path)
    assert store.records(KEY) == []
    aside = _set_aside(path)
    assert len(aside) == 1
    assert aside[0].read_text(encoding="utf-8") == "{nao e json"
    store.decide(KEY, ROW, APPROVED, "SE Teste")
    assert aside[0].read_text(encoding="utf-8") == "{nao e json"
    assert _set_aside(path) == aside


def test_a_file_of_the_wrong_shape_is_set_aside_too(tmp_path):
    for i, text in enumerate(['{"version": 99}', "[]"]):
        path = tmp_path / f"d{i}.json"
        path.write_text(text, encoding="utf-8")
        assert DecisionStore(path).records(KEY) == []
        aside = _set_aside(path)
        assert len(aside) == 1
        assert aside[0].read_text(encoding="utf-8") == text


def test_a_file_that_is_not_utf8_is_set_aside_and_never_overwritten(tmp_path):
    """Valid JSON saved as latin-1, as a hand edit on Windows can leave it.

    `UnicodeDecodeError` is a `ValueError`, not an `OSError`: it used to
    escape the first read with the store already marked loaded, so the next
    call answered an empty store, nothing was set aside, and the first
    decision overwrote the file.
    """
    path = tmp_path / "d.json"
    raw = ('{"version": 1, "stations": {"se são joão": "SE São João"}, '
           '"records": []}').encode("latin-1")
    path.write_bytes(raw)
    store = DecisionStore(path)
    assert store.stations() == []
    assert store.records(KEY) == []
    aside = _set_aside(path)
    assert len(aside) == 1
    assert aside[0].read_bytes() == raw
    store.decide(KEY, ROW, APPROVED, "SE Teste")
    assert aside[0].read_bytes() == raw
    assert _set_aside(path) == aside
    assert DecisionStore(path).stations() == ["SE Teste"]


def test_a_byte_order_mark_is_read_not_set_aside(tmp_path):
    """Notepad saves UTF-8 with a BOM, and the content is still the file."""
    path = tmp_path / "d.json"
    DecisionStore(path).decide(KEY, ROW, APPROVED, "SE Teste")
    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
    again = DecisionStore(path)
    assert again.records(KEY) == [Record(APPROVED, ROW)]
    assert _set_aside(path) == []


def test_a_load_that_neither_read_nor_set_aside_is_tried_again(tmp_path, monkeypatch):
    """Only a state the store can stay in marks it loaded: after a failure
    that left the file unread and in place, the next call reads it."""
    path = tmp_path / "d.json"
    DecisionStore(path).decide(KEY, ROW, APPROVED, "SE Teste")
    store = DecisionStore(path)
    real = Path.read_bytes
    failed = []

    def once(self):
        if not failed:
            failed.append(self)
            raise RuntimeError("falha inesperada")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", once)
    with pytest.raises(RuntimeError):
        store.stations()
    assert store.stations() == ["SE Teste"]
    assert store.records(KEY) == [Record(APPROVED, ROW)]
    assert _set_aside(path) == []


def test_a_station_whose_decisions_were_all_undone_is_not_suggested(tmp_path):
    path = tmp_path / "d.json"
    store = DecisionStore(path)
    other = ("se outra", *KEY[1:])
    store.decide(KEY, ROW, APPROVED, "SE Teste")
    store.decide(other, ROW, APPROVED, "SE Outra")
    store.decide(KEY, ROW, None, "SE Teste")
    assert store.stations() == ["SE Outra"]
    assert DecisionStore(path).stations() == ["SE Outra"]


def test_two_threads_deciding_at_once_lose_nothing(tmp_path):
    path = tmp_path / "d.json"
    store = DecisionStore(path)
    keys = [("se teste", "4xx", "S1", f"V{i}", "value") for i in range(20)]

    def work(i):
        store.decide(keys[i], frozenset({("A", str(i)), ("B", "x")}), APPROVED, "SE Teste")

    threads = [threading.Thread(target=work, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    reloaded = DecisionStore(path)
    assert all(len(reloaded.records(k)) == 1 for k in keys)


def test_an_unreadable_file_that_cannot_be_set_aside_is_never_overwritten(tmp_path, monkeypatch):
    path = tmp_path / "d.json"
    path.write_text("{nao e json", encoding="utf-8")

    def fail(*a, **k):
        raise OSError("read-only")

    monkeypatch.setattr("pacct.web.settings_compare.decisions.os.replace", fail)
    store = DecisionStore(path)
    assert store.records(KEY) == []
    assert store.stations() == []
    with pytest.raises(OSError):
        store.decide(KEY, ROW, APPROVED, "SE Teste")
    assert path.read_text(encoding="utf-8") == "{nao e json"
    assert store.records(KEY) == []


def test_a_failed_save_leaves_memory_as_it_was(tmp_path, monkeypatch):
    store = DecisionStore(tmp_path / "d.json")
    other = frozenset({("A", "1")})
    store.decide(KEY, other, APPROVED, "SE Teste")

    def fail(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr("pacct.web.settings_compare.decisions.atomic_write_text", fail)
    with pytest.raises(OSError):
        store.decide(KEY, ROW, APPROVED, "Outra")
    assert store.records(KEY) == [Record(APPROVED, other)]
    assert store.stations() == ["SE Teste"]
