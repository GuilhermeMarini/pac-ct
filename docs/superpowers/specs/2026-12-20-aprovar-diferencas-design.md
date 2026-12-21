# Comparador de Ajustes — approve or reject each difference

*2026-12-20 — design*

## Intent

The comparator shows where relays disagree. During commissioning, someone has
to go through those differences and decide, one by one, whether each is meant
to be there or is a mistake. Today the only record of that review is in the
reviewer's head. It is lost as soon as they click "Trocar grupos", read the
relay again, or come back the next day.

In step 3 (Diff), every row with a difference gets an **Aprovar / Rejeitar**
control. A decision turns the row's status into **APROVADO** or **REJEITADO**.
The decision is remembered, so it comes back whenever the same difference shows
up again. A relay nobody has reviewed always makes its rows ask again.

The record stays inside the tool. Nothing is exported.

## Goals

- Approve or reject each differing field row of the diff, and undo either.
- APROVADO and REJEITADO are statuses in their own right: a label, a filter
  pill, a row tint, a count.
- A decision comes back in any later comparison that contains the same
  difference: the same relays, with the same values, in the same field. This
  holds across sessions, server restarts, a re-saved RDB whose other relays
  changed, and a new online reading of the same relay.
- When a relay joins a comparison, the earlier decisions are not lost. They
  show on the cells already reviewed, and the row asks again because the new
  relay has not been reviewed.
- Decisions are kept **per substation**, named by the user in step 1. The same
  relay names with the same values in another substation start fresh.

## Non-goals

- Export, report or sign-off sheet. There is no date, no author and no comment
  on a decision.
- One decision for a whole variable. Decisions are per field: a latch's `set`
  and `reset` are judged separately.
- Bulk actions ("aprovar todos da aba").
- A screen to browse, search or clear all decisions.
- Any change to the verdicts themselves (`model.py`'s comparison).

## Anti-goals (what would make this a failure even if it works)

- **A wrong setting shown as approved on a relay nobody reviewed.** This is the
  rule every other choice below gives way to.
- A decision that survives a change in the value it was about.
- The tool failing to start, or a comparison failing, because the decisions
  file is missing, unreadable or corrupt.
- The test suite reading or writing the developer's real data folder.

## Constraints

- Project conventions: Portuguese, accented UI strings; English identifiers,
  comments and docstrings; no relative imports; all paths from `pacct/paths.py`;
  `mypy` (no arguments) and `ruff check .` stay clean.
- No colours of the tool's own. Use theme tokens (`--ok`, `--err`,
  `--tint-ok`, `--tint-err`, …) and the existing `j-*` verdict classes. The
  result must be checked in a browser in all three themes (caderno, folha,
  régua): nothing in the suite runs JavaScript.
- A new route is not done until it is in `docs/HTTP-CONTRACT.md` **and**
  `tests/declared_routes.py`. `tests/test_http_contract.py` fails on either
  side missing.
- The server is a `ThreadingHTTPServer`: two requests can write decisions at
  once.
- `static/js/settings_compare/index.js` is hand-written and served as is. It is
  not one of the built bundles in `frontend/bundles.json`.

## Approaches considered

| | Where decisions live | Where "is this row still approved?" is decided | Verdict |
|---|---|---|---|
| **A** | JSON file under the app's data folder, written by the server | server, while building `/diff` | **chosen** |
| B | browser `localStorage` | browser | rejected |
| C | JSON file, written by the server | browser | rejected |

**A was chosen** because the matching rules (below) are the subtle part, and on
the server they are covered by pytest. It also makes decisions shared by
everyone using the server, and they survive a restart. It costs a new route.

**B** is the smallest change, but each browser keeps its own copy: Chrome and
Edge on the same laptop don't share it, and neither do two engineers on the
same server. Clearing browser data wipes it, and the rules would have no tests.
**C** has A's storage with B's untested logic.

Identity was settled separately, against the file hash the user first proposed:

- **The file's sha256 was rejected as the identity.** Re-saving an RDB in
  QuickSet after changing one relay gives it a new hash, and every relay in it
  would lose its decisions. An online reading has no file hash: each reading is
  `online-<random id>`. So "file vs relay online", where most approvals happen,
  would never remember anything.
- **Chosen:** relay name plus the exact value. This is the user's reasoning
  ("same inputs give the same differences, so the same verdict") applied to a
  single row instead of a whole file.

How a new relay affects an earlier decision was also put to the user:

- *Option 1, rejected:* the row stays APROVADO if the new relay only repeats a
  value already reviewed in that row. This lets a relay nobody looked at pass
  unseen.
- *Option 2, chosen:* the row goes back to pending, and the earlier decision
  stays visible as a mark on the cells already reviewed.

The scope across substations came up in the builder check and was put to the
user. Relay names such as `QPC1_TR1_UPC1` follow a template and repeat from
station to station, so relay name plus value alone would carry an approval made
in station A into station B. The files cannot tell stations apart:

- In the Quatro Marcos RDB, `TID` is filled on only some relays, and `RID` is
  free text.
- The file name changes with each revision (`SE QUATRO MARCOS 20260510` →
  `055_SE_QUATRO_MARCOS_R1l_20260519`).

- *Shared across the whole server, rejected:* this works only if relay names
  never repeat between stations.
- *A "Subestação" field typed by the user, chosen.* The risk that remains is
  forgetting to change the field when switching stations. That is why the
  field is shown above the diff, and why existing names are offered as
  suggestions.

## Design

### What the user sees (step 1)

- A **Subestação** text field at the top of step 1, above "Fonte dos dados".
- **Pre-filled** with the last name used in this browser, from `localStorage`.
- **Suggestions** (`<datalist>`) list every substation already in the decisions
  file. This keeps a typo ("SE Q. Marcos") from silently starting a new, empty
  station.
- **Optional.** With no name, the comparison works exactly as today. The
  Auditoria column then shows no buttons, and its header says "Informe a
  subestação no passo 1 para aprovar ou rejeitar". *(My call: an unnamed bucket
  would bring back the shared-across-stations risk the user rejected.)*
- Steps 2, 3 and the reading step show the name in the context line above the
  stepper (`#ctx`), in both modes. To change it, go back to step 1 and compare
  again.

### What the user sees (step 3)

```
Variável  Campo  QPC1_TR1   QPC1_TR2   QPC1_TR3   Status                   Auditoria
PSV01     set    IN101      IN102      IN101      APROVADO  era DIFERENTE   [✓]  ✗
PLT03     set    IN201 ✓    IN202 ✓    IN203      DIFERENTE                 ✓   ✗
PCT02     input  RB01       RB05       RB01       REJEITADO  era DIF. VB    ✓  [✗]
TR        value  …          …          …          IGUAL
```

- A new last column, **Auditoria**. Every field row whose verdict is not
  `EQUAL` gets two buttons, ✓ Aprovar and ✗ Rejeitar. This includes the
  comment-only, VB, displaced, equivalent and one-sided verdicts (`MISSING`,
  `ONLY_FILE`, `ONLY_ONLINE`). The button for the current decision is shown as
  pressed, and clicking it again clears the decision. The exceptions are under
  "When a row cannot be decided" below. The page draws buttons from the field's
  `decidable` flag and never works it out itself.
- A decided row's **Status** cell shows APROVADO or REJEITADO, followed in
  smaller text by the original verdict ("era DIFERENTE"), so the kind of
  difference is not lost.
- In a **pending row with an earlier decision inside it** (PLT03 above), each
  cell that was part of that decision carries a small ✓ mark.
- **Variable level.** A variable is REJECTED if any of its fields is rejected.
  It is APPROVED if none is rejected, none is pending, and at least one is
  approved. Otherwise its status is the existing worst-verdict logic, run over
  its **pending** fields only. That status drives the row tint, the filter
  pills and the counts.
- **Filters:**
  - Two new pills, APROVADO (dot `--ok`) and REJEITADO (dot `--err`), after the
    existing ones. Both are on by default.
  - A new **"pendentes"** button next to "só diffs", showing every status
    except IGUAL, APROVADO and REJEITADO.
  - "só diffs" keeps its meaning: everything but IGUAL, decided rows included.
  - "todos" and "nenhum" cover the new pills.
- **Counts:**
  - The number on a group tab counts pending variables only: not EQUAL, not
    APPROVED, not REJECTED, and, as today, not one-sided.
  - The tab's tooltip adds "N rejeitados" when there are any.
  - The summary line under the table adds the APROVADO and REJEITADO counts.
- A new note in the side panel (`col-notes`) explains in one or two sentences
  that a decision is remembered per substation, by relay and value; that it is
  shared by everyone using this server; and that it comes back pending when a
  relay that was not reviewed is added.
- If the decision request fails, the row stays as it was, and the reason goes
  to the status line (`setStatus(..., 'err')`).

### Identity and matching rules

These rules are the heart of the feature and must live in Python, as pure
functions that can be tested without HTTP.

- **Station key:** the typed substation name with spaces trimmed, inner runs
  of whitespace collapsed to one, and `casefold()` applied. So
  `"SE Quatro  Marcos "` and `"se quatro marcos"` are one station. The name as
  first typed is kept as its label for the suggestion list. An empty key means
  no station, and nothing is matched or recorded.
- **Field key:** `(station, family, group, variable, field)`. For example,
  `("se quatro marcos", "4xx", "L1", "PSV01", "set")`.
- **Cell:** `(relay_name, value)`.
  - `relay_name` is the `RelayModel.relay_name` (the cell's `label`). For an
    online reading this is the file relay's name.
  - `value` is the field's `raw` text exactly as `CellPayload.value` holds it,
    or `None` when the field is absent in that relay.
- **A row's cells, `C`:** the set of the row's cells, one per relay column.
- **Record:** `(field key, decision, R)`, where `decision` is `approved` or
  `rejected` and `R` is the set of cells the decision was made on.

A row's state:

1. **REJECTED** if some rejected record for the field key has `R ⊆ C`. The
   exact situation that was rejected is still present. Adding a relay does not
   hide it.
2. Otherwise, **APPROVED** if some approved record for the field key has
   `C ⊆ R`. Everything in the row was part of one approved review.
3. Otherwise, **pending**. Its `reviewed` cells are the union of the `R`s of the
   records with `R ⊆ C`. Only approved records can match here, and only
   strictly smaller ones: an equal `R` is case 2.

Clicking **Aprovar** or **Rejeitar** on a row with cells `C`:

1. Remove every record that **governs** the row: approved records with
   `C ⊆ R`, and rejected records with `R ⊆ C`.
2. Add `(key, decision, C)`.

**Approved** records strictly inside `C` (`R ⊂ C`) are **kept** by a click on
a larger row. Each one is a separate review of a smaller comparison:

- approving A/B and then rejecting A/B/C leaves A/B approved;
- undoing A/B/C leaves the earlier A/B review in place;
- the ✓ marks on A and B keep showing in any other larger comparison.

A rejected record inside `C` is not kept: it governs the row (rule 1), so
rejecting A/B and then approving A/B/C replaces the rejection.

The file holds one record per review, plus any later review that superseded
it. For decisions that do not conflict, the result does not depend on the
order of clicks. Two decisions conflict when one governs the other's row
(approving A/B/C and rejecting A/B, in either order), and then the last one
wins. *(Builder-check call: an earlier draft pruned subsumed records, which
made the result depend on the order of clicks even without a conflict.)*

**Undo** (clicking the pressed button again) removes every record that governs
the row. This reaches outside the current view, deliberately: undoing, in an A/B
view, a row that was approved in an A/B/C comparison also un-approves it in
A/B/C. The record is one review, and undoing it undoes that review.

**When a row cannot be decided.** The row shows no buttons, its field carries
`decidable: false`, and `/decision` refuses it with 400. This happens in two
cases:

- **The online reading is of a different relay** (`OnlineSource.matches` is
  false: the user clicked "Comparar mesmo assim"). Both cells would carry the
  file relay's name, so a decision would record the other device's values
  under relay X. A later comparison of file X with the real X could then show
  APROVADO for a device nobody looked at. The whole table is undecidable, and
  the Auditoria header says why. *(Builder-check call.)*
- **An `ONLY_FILE` row in a group the relay did not read whole.** A group is
  read whole when its reading row is `state == "ok"` with no `note`. Read in
  part (`ok` with a note), refused, absent, still running or never asked for,
  it was not, and a setting missing there is a gap in the reading, not a fact
  about the relay: approving it would record "X may lack this setting" as
  reviewed. `OnlineSource` carries the keys of the groups read whole (`whole`;
  the reading's rows already carry `key`), and an `ONLY_FILE` row is
  decidable only in one of them. Lines the settings reader skipped in an RDB
  (`ParsedSettings.unread`) are not treated this way: they are rare, and the
  table already says so above it. *(Builder-check call.)*

Worked cases. All are for one field key, and each must be a test.

| Saved | Compared now | State |
|---|---|---|
| approved {A=x, B=y} | A=x, B=y | APPROVED |
| approved {A=x, B=y} | A=x, B=y, C=x | pending, A and B marked |
| approved {A=x, B=y} | A=x, B=y, C absent | pending, A and B marked |
| approved {A=x, B=y} | A=x, B=w | pending, no marks (B's value changed) |
| approved {A=x, B=y, C=x} | A=x, B=y | APPROVED |
| rejected {A=x, B=y} | A=x, B=y, C=x | REJECTED |
| rejected {A=x, B=y, C=z} | A=x, B=y | pending, no marks |
| approved {A=x, B=y} and rejected {A=x, B=y} | A=x, B=y | REJECTED (rejection wins) |
| approved {X=v1, X=v2} (online: file and device share the name) | X=v1, X=v2 | APPROVED |
| — | A=x, B=x, C=z | pending, no marks (new difference) |

A row is compared as a **set** of cells. Two relays with the same name and the
same value count once. That is correct: the same relay with the same value is
the same thing reviewed.

### Storage

- **File:** a new constant in `pacct/paths.py`,
  `SETTINGS_DECISIONS_FILE = CACHE_DIR / "settings_compare_decisions.json"`.
  The GLV's notes set the precedent: `cache/` is documented as holding the
  dashboard's annotations, it sits under `DATA_ROOT` (so `userdata/` in a
  versioned install), and the portable updater keeps it.
- **Format:**
  `{"version": 1, "stations": {station_key: label, ...}, "records":
  [{"station", "family", "group", "variable", "field", "decision", "cells":
  [[relay_name, value_or_null], ...]}]}`.
- **Store:** a `DecisionStore(path)` in a new `settings_compare/decisions.py`.
  - It loads lazily on first use and keeps records in memory, indexed by field
    key.
  - One `threading.Lock` guards reads and writes.
  - Every change is written with `paths.atomic_write_text`.
  - The store is the **process's**, like the GLV's `NOTES`, because decisions
    are shared across visitors.
- **Unreadable or corrupt file:** log a warning, rename the file aside
  (`<name>.corrupt-<timestamp>`), and start empty. Never overwrite a file that
  could not be read, and never fail `/diff` because of it.
- **Injection:**
  - `build_settings_compare_handler(logger, sessions, make_client=...,
    decisions=None)`.
  - `None` means the process-wide store at `SETTINGS_DECISIONS_FILE`, created
    on first use.
  - Tests pass a store on `tmp_path`. **Every existing settings_compare harness
    must pass one as well** (`tests/test_web_routes_settings_compare.py`,
    `tests/test_web_routes_settings_compare_online.py` and any other that calls
    `/diff`). Otherwise the suite reads the developer's real file, and its
    results depend on what that person has approved.

### Payload changes to `POST /diff` and `GET /state`

Added, and nothing removed:

- `/state` gains `stations`: the labels of the substations already in the
  decisions file, sorted, for the step-1 suggestions.
- The `/diff` **body** gains `station` (the typed name, possibly empty). An
  empty or missing station gives every field `review: null`, `reviewed: []`
  and `decidable: false`. The top level of the payload carries
  `station: <label or null>`, so the page can word the Auditoria header.
- Each **field** gains:
  - `review`: `"approved"`, `"rejected"` or `null`.
  - `reviewed`: a list of the cell `relay` keys (`"rdb_key|relay_name"`) that
    carry the ✓ mark. It is empty unless `review` is `null`.
  - `decidable`: whether the row gets buttons. It is false for `EQUAL`, with
    no station, and in the two cases under "When a row cannot be decided".
- Each **variable** gains `status`: `"APPROVED"`, `"REJECTED"`, or the
  pending-fields worst verdict described above (which is `EQUAL` when every
  field is equal). `worst_verdict` keeps its current meaning.

The client switches from `worst_verdict` to `status` for the row tint,
filtering and counting.

### New route: `POST /decision`

- **Body:** `{station, relays: [{rdb_key, relay_name}], group, variable,
  field, decision}`, where `decision` is `"approved"`, `"rejected"` or `null`.
  The first decision under a new station key also records its label.
- **The server reads the values itself.** It never trusts values sent by the
  page. It resolves the relays as `/diff` does (`_ensure_rdbs`, the relay
  cache), rebuilds that one variable's row for that group, and builds `C` from
  it.
- **Answer:** `200 {"variable": <the variable, exactly as /diff would now send
  it>}`. The page swaps it into `S.diff` in place and re-renders the table,
  tabs, filters and summary from there.
- **Refusals**, all 400 with `{"error": ...}` in Portuguese:
  - malformed JSON;
  - an empty or missing `station` ("Informe a subestação");
  - a relay that cannot be found, or relays of different families;
  - a group, variable or field not in that comparison;
  - a field whose verdict is `EQUAL` ("nada a decidir"), or that is
    otherwise not `decidable`;
  - a `decision` outside the three values.
- **Docs:** add the route to `tests/declared_routes.py` and
  `docs/HTTP-CONTRACT.md`. The tool's count there goes from 9 to 10. Add a short
  paragraph on the decision rules, the station scope, and the new `/diff` and
  `/state` keys.

### Client (`index.js`, `index.html`)

- The step-1 Subestação field: read from and saved to `localStorage` on input,
  with its `<datalist>` filled from `/state`'s `stations`. It is sent as
  `station` with `/diff` and with every `/decision`.
- `runDiff` keeps the refs it sent (`S.diffRefs`) so `/decision` can send the
  same ones.
- `VERDICT_LABEL`, `VERDICT_J` and `VERDICT_TITLES` gain `APPROVED`
  (`APROVADO`, `j-ok`) and `REJECTED` (`REJEITADO`, `j-err`).
  `S.visibleVerdicts` gains both.
- Row tint: `tr.var-row.v-APPROVED` uses `--tint-ok`, and
  `tr.var-row.v-REJECTED` uses `--tint-err`.
- `nCols` grows by one for the section header's `colspan`.

## Testing

- **Unit tests** for the matching and apply functions, covering every row of
  the worked-cases table, plus:
  - re-approving a pending row adds one record and keeps the smaller one;
  - approve A/B, then reject A/B/C: A/B stays APPROVED;
  - undo removes exactly the governing records, and A/B survives undoing
    A/B/C;
  - for decisions that do not conflict, the result does not depend on the
    order of clicks.
- **Station tests:**
  - a decision made under station S1 does not apply under S2, with the same
    relays and values;
  - names that differ only in case and spacing are the same station;
  - with no station, `/diff` has no review data and `decidable` is false
    everywhere, and `/decision` refuses with 400;
  - `/state` lists the station labels.
- **Route tests for the undecidable cases:** a mismatched online source gives
  `decidable: false` everywhere, and `/decision` refuses it; an `ONLY_FILE` row
  in a group the relay did not read whole is refused as well, and one in a
  group it read whole is not.
- **Store tests:**
  - write, then reload from disk, gives the same answers;
  - a corrupt file is renamed aside and the store starts empty;
  - a missing file is empty, not an error.
- **Route tests** through `tests/web_harness.py`, with an injected store on
  `tmp_path`:
  - approve, then `/diff`, shows `review: "approved"` and `status: "APPROVED"`;
  - undo returns it to pending;
  - each refusal returns 400;
  - with a third relay added to the existing fake RDB, the A/B approval leaves
    the A/B/C row pending, with A and B in `reviewed`.
- **Contract:** `tests/test_http_contract.py` passes with the new route
  declared.
- **Browser:** `python3 app.py --web`, in all three themes with the console
  open. Check file vs file with two relays, then add a third; check file vs
  relay online. Note that the online path needs a bench relay to verify end to
  end.

## Left to the builder

- Button and mark styling within the theme tokens, including how the pressed
  state looks in each theme.
- How `compute_diff_payload` is refactored so `/diff` and `/decision` build a
  variable's payload with the same code (`_sided`, `_worst`, `_var_payload` are
  closures today).
- Whether `model.collect_variables` gains a filter to build a single variable,
  or `/decision` builds the whole group and picks one.
- The exact wording of the side-panel note and of the tooltips.
- Release and version bump: not part of this change.
