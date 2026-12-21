# Approve or reject each difference — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** In the Comparador de Ajustes' step 3, let the user approve or reject each differing field. The decisions are remembered per substation, by relay name and exact value, and come back in later comparisons.

**Architecture:**
- **`decisions.py`** (new) holds two things:
  - the pure matching rules: a row is a set of `(relay_name, value)` cells, and records are matched by subset;
  - a process-wide, lock-guarded JSON store.
- **`state.py`** stamps each field and variable of the `/diff` payload with its review state, and gains `decide()`.
- **`handler.py`** adds `POST /decision`, a station on `/diff`, and the station list on `/state`.
- **The page** (`index.js`, `index.html`) only draws what the server says.

**Tech Stack:** Python 3.13+, stdlib only (`json`, `threading`, `dataclasses`), pytest, and hand-written browser JavaScript.

**Spec:** `docs/superpowers/specs/2026-12-20-aprovar-diferencas-design.md`. Read it before any task: it is the source of every rule below.

**Baseline:** 1338 tests pass on `approve-compare-differences` (`.venv/bin/python -m pytest tests/ -q`, 56 s).

## Global Constraints

**Code and language**
- Strings the user sees (the page, error messages) are in Portuguese, with accents.
- Identifiers, comments and docstrings are in English. When editing an existing file, match that file.
- No relative imports: always `from pacct.x import y`.
- Every filesystem path comes from a `pacct/paths.py` constant.
- `.venv/bin/python -m ruff check .` stays clean.
- `.venv/bin/python -m mypy` stays clean. Run it with **no arguments**: `mypy.ini` sets the files. Do not add `# type: ignore`.

**Page and styling**
- The tool defines no colours of its own. Use theme tokens (`--ok`, `--err`, `--tint-ok`, `--tint-err`, `--text-2`, `--border`, `--accent`, …) and the existing `j-*` verdict classes.
- `src/pacct/web/static/js/settings_compare/index.js` is hand-written and served as is. It is not built.

**Routes and the decisions file**
- A new route is not done until it is in `docs/HTTP-CONTRACT.md` **and** `tests/declared_routes.py`.
- The server is a `ThreadingHTTPServer`. The decisions store is guarded by one `threading.Lock`, and every write goes through `paths.atomic_write_text`.
- Tests never read or write the developer's real `cache/`. Every test that reaches `/state`, `/diff` or `/decision` passes a `DecisionStore` on `tmp_path`.

**Git**
- Commit on branch `approve-compare-differences`, never on `main`.
- Commit subject: a short imperative sentence, with no `feat:`-style prefix.
- Commit body: prose saying why, closing with a verification line such as `1352 tests, ruff and mypy clean.`
- **No `Co-Authored-By` trailer**, and nothing in a commit or a tracked file names an AI assistant.

## Review Focus

1. **Two browsers deciding at the same moment.** Neither decision is lost, and the file on disk is always valid JSON. *(Task 2: `test_two_threads_deciding_at_once_lose_nothing`.)*
2. **Odd characters in names and values.** Accented relay names (`LT1_UPC1 LT SÃO JOÃO`), and values holding quotes, commas or a `# comment`, round-trip through the file and still match. *(Task 2: `test_a_decision_survives_a_restart`.)*
3. **A station typed as only spaces counts as no station.** `/diff` offers no buttons, and `/decision` refuses it. *(Task 4: `test_a_blank_station_is_refused`.)*
4. **A `/decision` body with no `decision` key** is refused with 400. It is never taken as an undo. *(Task 4: `test_a_body_without_a_decision_is_refused`.)*
5. **The table stays where it was.** Clicking ✓ or ✗ on row 300 of a long group re-renders the table without scrolling it back to the top. *(Task 5: browser step.)*

---

### Task 1: The matching rules

**Files:**
- Create: `src/pacct/web/settings_compare/decisions.py`
- Test: `tests/test_settings_compare_decision_rules.py`

**Interfaces:**
- Produces, in `pacct.web.settings_compare.decisions`:
  - `APPROVED = "approved"` and `REJECTED = "rejected"`.
  - `Cell = tuple[str, str | None]`: `(relay_name, raw value, or None when absent)`.
  - `FieldKey = tuple[str, str, str, str, str]`: `(station_key, family, group, variable, field)`.
  - `@dataclass(frozen=True) class Record: decision: str; cells: frozenset[Cell]`.
  - `@dataclass(frozen=True) class Review: status: str | None; reviewed: frozenset[Cell]`.
  - `station_key(name: str) -> str`
  - `review_of(records: Sequence[Record], row: frozenset[Cell]) -> Review`
  - `apply_decision(records: Sequence[Record], row: frozenset[Cell], decision: str | None) -> list[Record]`

- [ ] **Step 1: Write the failing tests**

```python
import pytest
from pacct.web.settings_compare.decisions import (
    APPROVED, REJECTED, Record, apply_decision, review_of, station_key)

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

def test_station_names_ignore_case_and_spacing():
    assert station_key("  SE Quatro   Marcos ") == station_key("se quatro marcos") == "se quatro marcos"

def test_a_blank_station_is_no_station():
    assert station_key("   ") == station_key("") == ""
```

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `.venv/bin/python -m pytest tests/test_settings_compare_decision_rules.py -q`
Expected: collection error, `ModuleNotFoundError: pacct.web.settings_compare.decisions`.

- [ ] **Step 3: Implement the names in Interfaces**

`review_of` follows the spec's three cases, in order:
1. REJECTED if some rejected `R ⊆ row`.
2. APPROVED if some approved record has `row ⊆ R`.
3. Otherwise pending, and `reviewed` is the union of every `R` with `R ⊆ row`.

`reviewed` is empty unless the status is `None`.

`apply_decision`:
- Drop the records that govern the row: approved with `row ⊆ R`, and rejected with `R ⊆ row`.
- Append `Record(decision, row)` unless `decision` is `None`.
- Never drop a record strictly inside `row`.
- Raise `ValueError` for any decision other than `APPROVED`, `REJECTED` or `None`.

`station_key` is `" ".join(name.split()).casefold()`.

The module docstring states the rules and links the spec, matching how `model.py` and `state.py` open.

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `.venv/bin/python -m pytest tests/test_settings_compare_decision_rules.py -q && .venv/bin/python -m ruff check . && .venv/bin/python -m mypy`
Expected: all pass, and ruff and mypy are clean.

- [ ] **Step 5: Commit**

```bash
git add src/pacct/web/settings_compare/decisions.py tests/test_settings_compare_decision_rules.py
git commit   # subject: "Add the rules that decide whether a difference is still approved"
```

---

### Task 2: The decisions store

**Files:**
- Modify: `src/pacct/paths.py`. Add the constant next to `RDB_CACHE_DIR`, with a comment saying why it sits in `cache/` (the GLV notes are the precedent).
- Modify: `src/pacct/web/settings_compare/decisions.py`
- Test: `tests/test_settings_compare_decision_store.py`

**Interfaces:**
- Consumes: Task 1's `Cell`, `FieldKey`, `Record`, `Review`, `review_of`, `apply_decision`, `APPROVED`.
- Produces:
  - `paths.SETTINGS_DECISIONS_FILE: Path = CACHE_DIR / "settings_compare_decisions.json"`
  - `class DecisionStore`:
    - `__init__(self, path: Path, logger: logging.Logger | None = None)`: reads nothing until first use.
    - `records(self, key: FieldKey) -> list[Record]`: returns a copy.
    - `decide(self, key: FieldKey, row: frozenset[Cell], decision: str | None, station_label: str) -> Review`: applies the decision, writes the file, and returns the row's new review.
    - `stations(self) -> list[str]`: the labels, sorted case-insensitively.
  - `default_store() -> DecisionStore`: the process-wide store on `SETTINGS_DECISIONS_FILE`, created on the first call under a module lock. This is the same reasoning as the GLV's `NOTES`: decisions are shared by every visitor.
- File format, exactly as the spec gives it:
  - `{"version": 1, "stations": {station_key: label}, "records": [{"station", "family", "group", "variable", "field", "decision", "cells": [[relay_name, value_or_null], ...]}]}`
  - Cells are written sorted, with `None` before strings, so the output is stable.

- [ ] **Step 1: Write the failing tests**

Use `KEY = ("se teste", "4xx", "S1", "Z1P", "value")` and `ROW = frozenset({("LT1_UPC1 LT SÃO JOÃO", 'TPA1 AND "X",1 # liga'), ("LT2", None)})`.

- `test_a_missing_file_is_an_empty_store`:
  - `records(KEY) == []` and `stations() == []`;
  - the file is still not on disk.
- `test_a_decision_survives_a_restart`:
  - `decide(KEY, ROW, APPROVED, "SE Teste")`;
  - a **new** `DecisionStore` on the same path gives `records(KEY) == [Record(APPROVED, ROW)]` and `stations() == ["SE Teste"]`.
- `test_decide_returns_the_new_review`:
  - the return value's `.status == APPROVED`;
  - after `decide(KEY, ROW, None, "SE Teste")`, `.status is None`, and a reloaded store has no records for `KEY`.
- `test_the_first_label_of_a_station_is_kept`: decide under `"SE Teste"`, then under `"se  TESTE"` with the same key, and `stations() == ["SE Teste"]`.
- `test_a_corrupt_file_is_set_aside_and_the_store_starts_empty`:
  - write `"{nao e json"`;
  - `records(KEY) == []`;
  - exactly one `d.json.corrupt-*` exists next to the file, holding `"{nao e json"`;
  - after a `decide`, that aside file is unchanged.
- `test_a_file_of_the_wrong_shape_is_set_aside_too`: `'{"version": 99}'` and `'[]'` are each set aside, as above.
- `test_two_threads_deciding_at_once_lose_nothing`:
  - 20 threads, thread *i* deciding `("se teste", "4xx", "S1", f"V{i}", "value")` with `frozenset({("A", str(i)), ("B", "x")})`;
  - after joining, a reloaded store has a record for each of the 20 keys.

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `.venv/bin/python -m pytest tests/test_settings_compare_decision_store.py -q`
Expected: FAIL on `ImportError: DecisionStore`.

- [ ] **Step 3: Implement the names in Interfaces**

Load lazily under the store's lock. In memory, keep `dict[FieldKey, list[Record]]` and `dict[str, str]` for the labels.

- `decide`, under one lock acquisition: `apply_decision`; record `station_label.strip()` for `key[0]` if the key has no label yet and `decision` is not `None`; write the file; return `review_of(new_records, row)`.
- Any load failure other than a missing file (`OSError`, `json.JSONDecodeError`, wrong `version`, wrong shape):
  - `logger.warning(...)`;
  - `os.replace` the file to `f"{name}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}"`, adding `-1`, `-2`, … if that name already exists;
  - start empty.

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `.venv/bin/python -m pytest tests/test_settings_compare_decision_rules.py tests/test_settings_compare_decision_store.py -q && .venv/bin/python -m ruff check . && .venv/bin/python -m mypy`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/pacct/paths.py src/pacct/web/settings_compare/decisions.py tests/test_settings_compare_decision_store.py
git commit   # subject: "Keep the comparator's decisions in a file shared by the server"
```

---

### Task 3: Review state in the diff payload, and `decide()`

**Files:**
- Modify: `src/pacct/web/settings_compare/model.py`. `collect_variables` gains `only: str | None = None`.
- Modify: `src/pacct/web/settings_compare/state.py`
- Modify: `tests/test_settings_compare_online_diff.py`. In `test_the_online_column_carries_where_and_when_it_was_read`, the expected dict gains `"partial": ()`.
- Test: `tests/test_settings_compare_decisions_diff.py`

**Interfaces:**
- Consumes: Task 2's `DecisionStore`, and Task 1's `station_key`, `review_of`, `APPROVED`, `REJECTED`.
- Produces:
  - `model.collect_variables(models, group_key, only: str | None = None) -> list[VariableRow]`. With `only`, it returns at most that one variable.
  - `state.OnlineSource` gains a last field, `partial: tuple[str, ...] = ()`: the keys of the groups the reading got only in part.
  - `state.reading_status` fills `partial` with `tuple(row["key"] for row in snap["rows"] if row["state"] == "ok" and row["note"])`.
  - `state.compute_diff_payload(st, lock, relay_refs, group_keys, on_progress=None, *, decisions: DecisionStore | None = None, station: str = "") -> dict`. The top level gains `"station"`: the stripped label, or `None` when `station_key(station) == ""`.
  - `state.decide(st, lock, decisions: DecisionStore, *, station: str, relay_refs: list[dict], group: str, variable: str, field: str, decision: object) -> dict`. It answers `{"variable": <payload>}` or `{"error": <Portuguese message>}`.
  - Per field, the payload gains `review` (`"approved"`, `"rejected"` or `None`), `reviewed` (cell `relay` keys) and `decidable` (bool).
  - Per variable, the payload gains `status`.

**Rules to implement**, all from the spec's "Payload changes" and "When a row cannot be decided" sections:

- **A field's row.** `frozenset((c.label, c.value if c.present else None) for c in field.cells)`, under `FieldKey (station_key, family, group, variable, field)`.
- **`decidable` is false when any of these holds:**
  - the sided verdict is `EQUAL`;
  - the station key is empty;
  - any online source has `matches` false;
  - the sided verdict is `ONLY_FILE` and the group is in some online source's `partial`.
- **When `decidable` is false,** `review` is `None` and `reviewed` is `[]`, whatever the store holds.
- **A variable's `status`:**
  - `"REJECTED"` if any field is rejected;
  - else `"APPROVED"` if no field is pending (non-`EQUAL` and unreviewed) and at least one is approved;
  - else today's `_worst` logic, run over the pending fields only (the online one-sided rule included), and `"EQUAL"` when there are none.
- **The invariant:** with no decisions, `status == worst_verdict` for every variable.
- **Shared code.** `/diff` and `decide()` build a variable's payload with the same code, with no second copy of `_sided` or `_worst`. Lift the closures into module-level functions taking a small frozen context (family, station key, file names, online sources, store). Loading and normalising the relays is shared as well.
- **`decide()`, in order.** It refuses with `{"error": ...}`:
  1. a blank station: `"Informe a subestação"`;
  2. a decision not in `{APPROVED, REJECTED, None}`: `"decisão inválida"`;
  3. a relay that is missing or of another family: today's messages;
  4. a variable or field not in that group: `"variável não encontrada"` or `"campo não encontrado"`;
  5. an `EQUAL` field: `"nada a decidir"`;
  6. a field that is otherwise not decidable: `"esta linha não pode ser decidida"`.

  Then it calls `decisions.decide(..., station_label=station)` and returns the variable payload, rebuilt with `collect_variables(..., only=variable)`.

- [ ] **Step 1: Write the failing tests**

Build relays A, B and C in one RDB with `fake_rdb`. Each has `SET_S1.TXT` = `'[S1]\r\nRELAYTYPE,"SEL-411L-A"\x1c\r\nE21P,"1"\x1c\r\nZ1P,"{z}"\x1c\r\n'`, with models `SEL-411L-A`, registered in `st.rdbs` under the short sha. The field of `Z1P` is `"value"`. For the online cases, build the sides as `tests/test_settings_compare_online_diff.py::_payload` does. For multi-field cases, use 751 `set_L1.txt` `SV01`, `SV01PU`, `SV01DO` (fields `input`, `pickup`, `dropout`). The store is `DecisionStore(tmp_path / "d.json")`.

- `test_without_a_station_nothing_is_decidable`: `compute_diff_payload(..., decisions=store, station="  ")`.
  - every field has `decidable is False`, `review is None` and `reviewed == []`;
  - the payload's `station is None`.
- `test_status_is_the_worst_verdict_when_nothing_was_decided`: for A=5.00 and B=6.50 with station `"SE Teste"`, every variable's `status == worst_verdict`.
- `test_only_a_differing_field_is_decidable`:
  - `Z1P`'s field is decidable;
  - `E21P`'s is not.
- `test_approving_shows_approved_here_and_after_a_new_diff`:
  - `decide(..., variable="Z1P", field="value", decision=APPROVED)` returns a variable with `status == "APPROVED"` and a field with `review == "approved"`;
  - a fresh `compute_diff_payload` for A/B says the same.
- `test_a_third_relay_reopens_the_row_and_marks_the_reviewed_cells`:
  - approve on A/B, then diff A/B/C (C has `Z1P` = `7.00`);
  - the field has `review is None`;
  - its `reviewed` equals the `relay` keys of A and B;
  - the variable's `status == "DIFFERENT"`.
- `test_a_rejection_survives_a_third_relay`: reject on A/B, then diff A/B/C, and the status is `"REJECTED"`.
- `test_another_station_starts_fresh`:
  - approve under `"SE Teste"`, diff under `"SE Outra"`, and the status is `"DIFFERENT"`;
  - diff under `" se  TESTE "`, and the status is `"APPROVED"`.
- `test_a_variable_is_approved_only_when_all_its_differing_fields_are`:
  - 751 SV01 with input `IN101`/`IN102` and pickup `0.00`/`5.00`;
  - approve input, and the status is `"DIFFERENT"`;
  - approve pickup, and it is `"APPROVED"`;
  - reject pickup, and it is `"REJECTED"`.
- `test_a_mismatched_online_reading_allows_no_decision`:
  - online source with `matches=False`;
  - every field has `decidable is False`;
  - `decide` returns an `"error"`.
- `test_only_file_rows_of_a_group_read_in_part_are_not_decidable`:
  - online, `OnlineSource(..., partial=("S1",))`, file `CTRW` and `87TAPCC`, relay `CTRW` and `LL` (as in `_S1_FILE` and `_S1_RELAY`);
  - `87TAPCC` (`ONLY_FILE`) is not decidable;
  - `LL` (`ONLY_ONLINE`) is.
- `test_decide_refuses_what_it_cannot_record`, parametrised, each case returning `"error"` in the result:
  - blank station;
  - `decision="sim"`;
  - `variable="NAO_HA"`;
  - `field="nao_ha"`;
  - the `EQUAL` field `E21P`.
- `test_reading_status_names_the_groups_read_in_part`:
  - a stub with `.snapshot()` returning `state "done"`, rows `[{"key": "S1", "state": "ok", "note": "1 linha não reconhecida"}, {"key": "S2", "state": "ok", "note": ""}]` and the other keys `reading_status` reads, plus `.id` and `.extract_dir`;
  - after the call, `st.online[...]`'s `partial == ("S1",)`.
- `test_collect_variables_can_build_just_one`: `[v.name for v in model.collect_variables(models, "S1", only="Z1P")] == ["Z1P"]`.

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `.venv/bin/python -m pytest tests/test_settings_compare_decisions_diff.py -q`
Expected: FAIL. `compute_diff_payload` takes no `decisions`, and `state.decide` does not exist.

- [ ] **Step 3: Implement the interfaces and rules above in `model.py` and `state.py`**

- [ ] **Step 4: Run the tests and confirm they pass, with the rest of the tool's tests unchanged**

Run: `.venv/bin/python -m pytest tests/test_settings_compare_decisions_diff.py tests/test_settings_compare_online_diff.py tests/test_settings_compare_online.py tests/test_web_routes_settings_compare.py tests/test_web_routes_settings_compare_online.py tests/test_grx.py -q && .venv/bin/python -m ruff check . && .venv/bin/python -m mypy`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/pacct/web/settings_compare/model.py src/pacct/web/settings_compare/state.py tests/test_settings_compare_decisions_diff.py tests/test_settings_compare_online_diff.py
git commit   # subject: "Say in the diff which differences were approved or rejected"
```

---

### Task 4: The routes, and the contract

**Files:**
- Modify: `src/pacct/web/settings_compare/handler.py`
- Modify: `tests/test_web_routes_settings_compare.py`. In `_harness` and `_harness_24xx`, pass `decisions=DecisionStore(tmp_path / "decisions.json")`. In `test_state_is_empty_for_a_visitor_with_no_files`, expect `{"rdbs": [], "stations": []}`.
- Modify: `tests/test_web_routes_settings_compare_online.py`. `_Tool` passes a store.
- Modify: `tests/test_grx.py`. `_compare_harness` passes a store.
- Modify: `tests/declared_routes.py`, `docs/HTTP-CONTRACT.md`
- Test: `tests/test_web_routes_settings_compare_decisions.py`

**Interfaces:**
- Consumes:
  - Task 3's `state.compute_diff_payload(..., decisions=, station=)` and `state.decide(...)`;
  - Task 2's `DecisionStore` and `default_store()`.
- Produces:
  - `build_settings_compare_handler(logger, sessions, make_client=mms_files.default_client, decisions: DecisionStore | None = None) -> type`. `None` means `default_store()`.
  - `GET /state` answers `{"rdbs": [...], "stations": store.stations()}`.
  - `POST /diff` reads `station` from the body (a non-string means `""`) and passes it with the store.
  - `POST /decision` takes the body `{station, relays, group, variable, field, decision}`:
    - 400 `"JSON invalido"` when the body does not parse;
    - 400 `"decisão ausente"` when the body has no `"decision"` key;
    - otherwise it runs `_ensure_rdbs` on the refs' keys, then `state.decide(...)`, answering 400 with an `"error"` and 200 with `{"variable": ...}`.

- [ ] **Step 1: Write the failing tests**

The harness is a copy of `tests/test_web_routes_settings_compare.py::_harness`, with a third 411L relay `QPC1_TR3` whose `Z1P` is `"7.00"`, and a store on `tmp_path`.

- `test_state_lists_the_stations_with_decisions`:
  - `[]` at first;
  - after an approval under `"SE Teste"`, `["SE Teste"]`.
- `test_approve_then_diff_then_undo`:
  - POST `/decision` (TR1, TR2; S1; Z1P; value; approved) answers 200 with `variable.status == "APPROVED"`;
  - `/diff` with `station` gives that field `review == "approved"`;
  - POST again with `decision: None`, and `/diff` gives `review is None` and `status == "DIFFERENT"`.
- `test_a_third_relay_reopens_through_the_routes`: approve TR1/TR2, then `/diff` TR1/TR2/TR3, and `reviewed` holds TR1's and TR2's keys.
- `test_a_decision_outlives_the_handler`: a second `build(...)` with a new `DecisionStore` on the same file shows the approval in `/diff`.
- `test_a_blank_station_is_refused`:
  - `/decision` with `station: "   "` is 400, and its error contains `"subestação"`;
  - `/diff` with it has every `decidable` false.
- `test_a_body_without_a_decision_is_refused`: 400, and a reloaded store has no record.
- `test_decision_refusals`, parametrised, each 400:
  - a body that is not JSON;
  - `decision: "sim"`;
  - an unknown relay;
  - the `EQUAL` field `E21P`;
  - an unknown variable.
- `test_another_relay_read_online_cannot_be_decided`, in `tests/test_web_routes_settings_compare_online.py`:
  - `_Tool(tmp_path, relay=relay_411l(rid="OUTRO"))`, read `L2` with `accept_mismatch=True`;
  - `/decision` on `PLT01S`, field as the `/diff` payload names it, is 400.

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `.venv/bin/python -m pytest tests/test_web_routes_settings_compare_decisions.py -q`
Expected: FAIL. The factory takes no `decisions`, and `/decision` is 404.

- [ ] **Step 3: Implement the handler changes, then update the two contract files**

- `tests/declared_routes.py`: add `Route("settings_compare", "POST", "/decision", "{station,relays,group,variable,field,decision} -- approve, reject or (null) clear one field's decision. Answers the variable as /diff now sends it.")`.
- `docs/HTTP-CONTRACT.md`:
  - add the row to the tool's table;
  - change `Mounted at /settings-compare — 9 routes` to 10;
  - change "the same 96 routes as data" to 97;
  - add a short paragraph: decisions are per substation, keyed by relay name and exact value; the review and status keys `/diff` now carries; `stations` on `/state`; the refusals.

- [ ] **Step 4: Run the tool's tests and the contract test, and confirm they pass**

Run: `.venv/bin/python -m pytest tests/test_web_routes_settings_compare_decisions.py tests/test_web_routes_settings_compare.py tests/test_web_routes_settings_compare_online.py tests/test_grx.py tests/test_http_contract.py -q && .venv/bin/python -m ruff check . && .venv/bin/python -m mypy`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/pacct/web/settings_compare/handler.py docs/HTTP-CONTRACT.md tests/declared_routes.py \
  tests/test_web_routes_settings_compare_decisions.py tests/test_web_routes_settings_compare.py \
  tests/test_web_routes_settings_compare_online.py tests/test_grx.py
git commit   # subject: "Add the route that records a decision on a difference"
```

---

### Task 5: The page

**Files:**
- Modify: `src/pacct/web/settings_compare/templates/index.html`. Add:
  - the station field in view 1, above "Fonte dos dados";
  - CSS for `.audit-cell`, the pressed state, `.rev` and `.was`, and the `tr.var-row.v-APPROVED` / `v-REJECTED` tints;
  - the "pendentes" toolbar button;
  - side note 6.
- Modify: `src/pacct/web/static/js/settings_compare/index.js`

**Interfaces:**
- Consumes: Task 4's routes and payload keys:
  - `/state.stations`;
  - `/diff` body `station`; payload `station`; field `review`, `reviewed` and `decidable`; variable `status`;
  - `POST /decision`.

**What to build**, every line from the spec's "What the user sees" sections:

*Step 1 (station field)*
- `#station` text input with a `<datalist id="station-list">` filled from `/state`'s `stations`.
- The value is saved to and restored from `localStorage['pacct.settings-compare.station']` on input.
- It is sent as `station` with `/diff` and with every `/decision`.
- `#ctx` shows `Subestação <b>…</b>` on every step but 1, in both modes, ahead of the existing online text.

*Step 3 (table)*
- `runDiff` keeps the refs it sent in `S.diffRefs`.
- A last column, `<th>Auditoria</th>`. Its `title` says why there are no buttons when `S.diff.station` is null ("Informe a subestação no passo 1 para aprovar ou rejeitar"), or when an online relay has `matches` false.
- `nCols` grows by one.
- A cell with `decidable` gets two buttons, ✓ (`title` "Aprovar") and ✗ (`title` "Rejeitar"). The one matching `review` has `aria-pressed="true"`, and clicking it sends `decision: null`.
- One delegated click listener on `#diff-content`.
- A status cell with a `review` shows `verdictSpan('APPROVED' | 'REJECTED')` plus `<span class="was">era ${VERDICT_LABEL[verdict]}</span>`.
- A value cell whose `relay` is in the field's `reviewed` gets `<span class="rev" title="Revisado em uma comparação anterior">✓</span>`.

*Filters and counts*
- `VERDICT_LABEL`, `VERDICT_J` and `VERDICT_TITLES` gain `APPROVED` (`APROVADO`, `j-ok`) and `REJECTED` (`REJEITADO`, `j-err`).
- `S.visibleVerdicts` gains both.
- `verdictOrder()` appends `['APPROVED', 'eq']` and `['REJECTED', 'diff']`.
- Row class, filtering, `countVerdicts` and `diffCount` read `v.status`, not `v.worst_verdict`.
- The tab number counts statuses other than `EQUAL`, `APPROVED`, `REJECTED` and the one-sided ones.
- The tab `title` adds `N rejeitados` when there are any.
- The summary line adds the APROV and REJ counts.
- "pendentes" shows every verdict but `EQUAL`, `APPROVED` and `REJECTED`.
- "só diffs" is unchanged.

*After a decision*
- On 200, replace that variable in the active group of `S.diff` (matched by `name`). Re-render the tabs, filters and table, keeping `.diff-wrap`'s `scrollTop` and `scrollLeft`.
- On failure, `setStatus(error, 'err')` and leave the row as it was.

- [ ] **Step 1: Implement the markup, CSS and script above**

- [ ] **Step 2: Run the screen-loading tests and confirm they pass**

Run: `.venv/bin/python -m pytest tests/test_frontend_build.py tests/test_web_routes_settings_compare.py -q`
Expected: all pass. The runtime-order test still finds the page's single tag last before `</body>`.

- [ ] **Step 3: Verify in a browser with the `web-check` skill**

Use the local web-check checklist, all three themes (caderno, folha, régua), with the console open and no errors.
- **File vs file, two relays:**
  - type a station;
  - approve one row and reject another;
  - the statuses, pills, counts and "pendentes" behave as specified.
- **Add a third relay:**
  - the approved row reopens, with ✓ marks on the first two cells;
  - the rejected row stays REJEITADO.
- **Review Focus 5:** in a long group (an `R` tab), decide a row far down, and the table does not jump.
- **Clear the station:** no buttons, and the header explains why.
- **Online:** needs a bench relay. If none is available, say so in the commit body.

- [ ] **Step 4: Commit**

```bash
git add src/pacct/web/settings_compare/templates/index.html src/pacct/web/static/js/settings_compare/index.js
git commit   # subject: "Let the comparator's table approve or reject each difference"
```

---

### Task 6: Whole-branch verification

**Files:** none new.

- [ ] **Step 1: Run the full local verification with the `check` skill**

This is ruff, mypy, pytest and `python3 tools/build_dist.py --no-vendor`, exactly as CI runs them.
Expected: everything passes, with about 1338 + the new tests.

- [ ] **Step 2: Run the attribution audit**

Run, from `pac-ct/`:

```bash
git log main..HEAD -i --grep=claude --grep=anthropic --grep=co-authored --format='%h %an %s'
git log main..HEAD --format='%an <%ae>%n%cn <%ce>' | sort -u
git grep -inE 'claude|anthropic' -- .
```

Expected:
- the first and third commands print nothing;
- the second prints only the user's own identity.
