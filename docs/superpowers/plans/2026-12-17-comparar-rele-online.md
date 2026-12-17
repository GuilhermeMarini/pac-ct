# Comparar com o relé online Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** With one relay marked, the Comparador de Ajustes reads the picked settings files from that relay over MMS and shows file × relay in the existing diff table.

**Architecture:** `sellib` learns the relay's own file spelling. In `pac-ct`, `online.py` reads the files in a thread into the session's folder, laid out as an extracted RDB relay, and registers that folder as one more source for the existing `/diff`. `target.py` decides which IP to offer. The comparison itself changes only in how it words one-sided and letter-case differences.

**Tech Stack:** Python ≥ 3.13, `py61850.FileTransfer` (0.5.x), `sellib`, stdlib HTTP through `pacct.web.mount`, hand-written JS. No new dependency.

**Spec:** `docs/superpowers/specs/2026-12-17-comparar-rele-online-design.md`
**Screens and copy:** `mockups/12-comparar-rele-online.html`. Its functions `setStep`, `updateContinueButton`, `barHint`, `startRead`, `stop`, `backToIp` and its CSS are the approved behaviour and wording.

## Global Constraints

- Branches: `relay-settings-files` in `sellib`, `compare-online` in `pac-ct`. Never commit to `main`.
- Commit subject: short imperative sentence, no prefix. Body: prose with the measured numbers, closing with a verification line. No trailers, no tool credits, in commits or in tracked files.
- Commits are local. Push, PR, tag and PyPI happen only in Task 9, each after an explicit go.
- **Relays: read-only.** Only FileDirectory, FileOpen, FileRead, FileClose on port 102, one relay at a time. Files from a real relay stay outside both repositories; no station name or address enters a tracked file.
- Screen text in Portuguese with accents; identifiers, comments and docstrings in English. No relative imports. Theme tokens only, no literal colours, fonts or radii.
- `mypy` (no arguments) and `ruff check .` clean. No formatter.
- A `sellib` change is not finished until `pac-ct`'s suite passes against it.
- Run everything with `pac-ct/.venv/bin/python`; `sellib` has no venv of its own.

## Review Focus

1. **A file in a layout the reader does not know** must say so on its line, never turn into a tab where everything is one-sided. → Task 5
2. **The connection drops halfway:** the reading fails with how many files were read; nothing partial is compared as if complete. → Task 5
3. **Starting again while a reading runs** (double click, "Ler de novo"): the old one stops; a session never holds two conversations with a relay. → Task 7
4. **A relay name with spaces and accents** (`LT1_UPC1 LT SÃO JOÃO`) works from the request to the folder and the column title. → Task 5
5. **The user types an IP while the SCD is still being read** (about 1 s on a 22 MB file): the late answer must not overwrite what was typed. → Task 8

## File Structure

| File | Responsibility |
|---|---|
| `sellib/src/sellib/settings.py`, `rdb.py` | the relay's spelling of a settings file; IP of the 24xx |
| `src/pacct/web/mms_files.py` (new) | what the two MMS file readers share: client, "missing file", "services off" |
| `src/pacct/web/settings_compare/target.py` (new) | which IP to offer for a relay of the file |
| `src/pacct/web/settings_compare/online.py` (new) | one reading: connect, identify, read, report. No HTTP |
| `src/pacct/web/settings_compare/state.py`, `model.py` | register a reading as a source; one-sided and letter-case verdicts |
| `src/pacct/web/settings_compare/handler.py` | four routes |
| `templates/index.html`, `static/js/settings_compare/index.js` | the screens |

---

### Task 1: Read the models not measured yet

The parser fix is about to be published on two models' evidence. This checks the other four first.

**Files:** Modify: `docs/superpowers/specs/2026-12-17-comparar-rele-online-design.md` ("What was measured")

**Interfaces:** Produces: for 311C, 751, 2414 and 2440, whether `/CFG.TXT` exists and has `[CLASSES]`, the settings paths, whether names are quoted, which non-data sections appear, and the RELAYTYPE string.

- [ ] **Step 1:** Take each relay's IP from the station's SCD. For each, into a folder outside the repositories: `.venv/bin/mms-files <IP> --list`, then `--get /CFG.TXT --out <dir>` and `--get-all --filter /SETTINGS/ --out <dir>`.
- [ ] **Step 2:** Record the five facts per model in the spec's table. A relay that does not answer or has file services off is recorded as that.
- [ ] **Step 3:** If a model differs from what Tasks 2 and 5 assume (names quoted or bare; non-data section `IOBOARDS`; paths under `/SETTINGS/`), amend those tasks before starting them.

---

### Task 2: sellib reads a settings file as the relay writes it

**Files:**
- Modify: `sellib/src/sellib/settings.py:38-45,94-150`, `sellib/src/sellib/rdb.py:52-65`
- Modify: `sellib/src/sellib/__init__.py`, `sellib/pyproject.toml` (version `3.4.0`, both)
- Test: `sellib/tests/test_settings_from_relay.py` (new)

**Interfaces:** Produces: `parse_settings_file(path) -> ParsedSettings` unchanged in signature; `relay_meta()` returns the IP of a 2414 and a 2440.

- [ ] **Step 1: Write the failing tests**

```python
RELAY = (b'[INFO]\r\nRELAYTYPE=SEL-411L\r\nPARTNO=0411L0X6X5C7D0XH5D424XX\r\n'
         b'[IOBOARDS]\r\nINT4_P, , , 24, 8, 0, 0, 1\r\nCFSINT2, , , 8, 15, 0, 0, 2\r\n'
         b'[O1]\r\n"OUT201","TPA1 AND NOT 3PT # ABRIR"\r\n"EMMSFS",Y\r\n"IN101PU",0.1250\r\n')
RDB = (b'[INFO]\r\nRELAYTYPE=SEL-411L\r\nPARTNO=0411L0X6X5C7D0XH5D424XX\r\n'
       b'[O1]\r\nOUT201,"TPA1 AND NOT 3PT # ABRIR"\r\nEMMSFS,"Y"\r\nIN101PU,"0.1250"\r\n')

def test_a_file_from_the_relay_reads_the_same_as_from_the_rdb(tmp_path):
    # both written as SET_O1.TXT in two folders
    assert [(l.key, l.value) for l in relay.lines] == [(l.key, l.value) for l in rdb.lines]
    assert relay.section == "O1"
    assert relay.info == rdb.info

def test_line_numbers_still_point_into_the_relays_own_file(tmp_path):
    assert relay.lines[0].lineno == 8

def test_the_address_of_a_2414_and_a_2440_is_read(tmp_path):
    # set_P1.txt: IPADDR,"192.0.2.36" ; Misc/Cfg.txt: RELAYTYPE=SEL-2414 / SEL-2440
    assert relay_meta(tmp_path, name) == (model, "192.0.2.36")

def test_the_address_is_read_with_a_quoted_name(tmp_path):
    # SET_P5.TXT: "IPADDR",192.0.2.25/24 on a 411L ; "IPADDRE" beside it is not taken
    assert relay_meta(tmp_path, name)[1] == "192.0.2.25"
```

- [ ] **Step 2:** Run `../pac-ct/.venv/bin/python -m pytest tests/test_settings_from_relay.py -q` in `sellib/`. Expected: 4 failed.
- [ ] **Step 3: Implement.** Both `_KV_*_RE` take an optional pair of quotes round the name and keep it out of the key. A module constant `_NOT_DATA = frozenset({"IOBOARDS"})` names sections whose lines are skipped and which never become `ParsedSettings.section`. `_IPADDR_RE` accepts the quoted name. `RELAY_FAMILY_IP_FILE` gains `"2xx": "set_p1.txt"`. Update the docstrings that say what a line looks like.
- [ ] **Step 4:** Run `pytest tests/ -q`, `ruff check .`, `mypy` in `sellib/`, then `pytest tests/ -q` in `pac-ct/`. Expected: all pass. (No line starts with a quote in any settings file of the local RDB corpus, so RDB reading cannot change.)
- [ ] **Step 5:** Bump both version literals to `3.4.0`. Commit: `Read settings files as the relay serves them`.

---

### Task 3: One-sided and letter-case verdicts

**Files:**
- Modify: `src/pacct/web/settings_compare/model.py` (`_compute_field_row`)
- Modify: `src/pacct/web/settings_compare/state.py` (`SettingsCompareState`, `compute_diff_payload`)
- Test: `tests/test_settings_compare_online_diff.py` (new)

**Interfaces:** Produces:

```python
# state.py
@dataclass(frozen=True)
class OnlineSource:
    ip: str
    read_at: str        # "HH:MM"
    model: str          # "487E-5"
    rid: str
    matches: bool       # same model and RID as the file's relay

SettingsCompareState.online: dict[str, OnlineSource]      # keyed like `rdbs`
def register_online(st, lock, key: str, extract_dir: Path, source: OnlineSource) -> None
```
`register_online` also stores an `RdbInfo` under `st.rdbs[key]`, with `sha256=key`, so `/diff` resolves it. Each entry of `payload["relays"]` gains `"online"`: `None` or the five fields as a dict.

- [ ] **Step 1: Write the failing tests** (files built with `tests.web_harness.fake_rdb`)

```python
def test_a_difference_only_in_letter_case_is_equivalent():
    # NETASPD "Auto" x "AUTO"
    assert row.worst_verdict == "EQUIVALENT"
    assert row.fields[0].note == "só muda maiúscula/minúscula"

def test_numbers_with_other_decimals_in_an_equation_are_equivalent():
    # 751 MV01: "SC02 * 1.00 + SC03 * 65000.00" x "SC02 * 1.0000 + SC03 * 65000.0000"
    assert row.fields[0].note == "mesmos números, com outras casas decimais"
    # and "1.00" x "1.01" in the same place stays DIFFERENT

def test_a_third_relay_that_really_differs_wins_over_letter_case():
    # "Auto", "AUTO", "100" -> DIFFERENT

def test_a_setting_on_one_side_says_which_side_when_one_source_is_online():
    assert verdicts == {"87TAPCC": "ONLY_FILE", "LL": "ONLY_ONLINE"}   # variable and field

def test_between_files_a_one_sided_setting_is_still_missing():
    assert verdict == "MISSING"

def test_the_online_column_carries_where_and_when_it_was_read():
    assert payload["relays"][0]["online"] is None
    assert payload["relays"][1]["online"] == {"ip": "192.0.2.25", "read_at": "14:32",
                                              "model": "411L", "rid": "LT1", "matches": True}
```

- [ ] **Step 2:** Run the file. Expected: 5 failed.
- [ ] **Step 3: Implement.** Letter case: in `_compute_field_row`, beside the `DISPLACED`/`VB_DIFF` downgrades, when every cell is equal under `casefold()` (kinds `enum` and `string`), or equal once the decimals of its standalone numbers are normalised (kinds `logic` and `string`). It goes here and not in `sellib`, whose `compare_enum` pins case sensitivity on purpose. One-sided: in `compute_diff_payload`, only when exactly one ref is in `st.online`, replace `MISSING` by the side that HAS the setting; a variable takes the verdict of its first one-sided field.
- [ ] **Step 4:** Run the whole suite. Expected: pass, including `test_web_routes_settings_compare.py` unchanged.
- [ ] **Step 5:** First commit of the branch: the spec, this plan and the mockup (its data comes from the tracked `samples/substation_demo.rdb`). Then commit: `Say which side a setting is missing from`.

---

### Task 4: Share what the two MMS file readers need

**Files:**
- Create: `src/pacct/web/mms_files.py`
- Modify: `src/pacct/web/glv/ser.py` (`_default_client`, `_is_missing`, `read_ser`, `explain`)
- Test: `tests/test_mms_files.py` (new); `tests/test_glv_ser.py` stays unchanged

**Interfaces:** Produces:

```python
MMS_PORT = 102
SOCKET_TIMEOUT = 10.0
def default_client(ip: str, port: int) -> FileTransfer
def is_missing(e: Exception) -> bool            # duplicate-filename or non-existent
def services_off(client) -> bool                # the root directory itself is "missing"
def failure_kind(e: Exception) -> str           # "unreachable" | "refused" | "lost" | "other"
```
`failure_kind`: text starting with `cannot connect` → unreachable; containing `expected CC` → refused; any other `TransportError` or `OSError` → lost; else other.

- [ ] **Step 1:** Write one test per `failure_kind` value, `is_missing` on both spellings and on `file-access-denied` (False), and `services_off` True/False with a fake client. Run. Expected: FAIL, no module.
- [ ] **Step 2:** Implement, and make `ser.py` use them. Its Portuguese messages do not change.
- [ ] **Step 3:** Run `tests/test_mms_files.py tests/test_glv_ser.py`. Expected: pass. Commit: `Share the MMS file client between readers`.

---

### Task 5: Read one relay

**Files:**
- Create: `src/pacct/web/settings_compare/online.py`
- Test: `tests/test_settings_compare_online.py` (new), with a `FakeRelay` that serves a `dict[str, bytes]`, records every call, and can raise on a given path

**Interfaces:**
- Consumes: Task 4; `sellib.rdb.relay_meta`, `sellib.settings.parse_settings_file`, `sellib.selogic.catalog.{Group, family_from_relaytype}`.
- Produces:

```python
ID_SETTING = {"4xx": ("SET_G1.TXT", "RID"), "3xx": ("SET_1.TXT", "RID"),
              "7xx": ("set_1.txt", "RID"), "2414": ("set_1.txt", "DID"), "2440": ("set_1.txt", "DID")}

@dataclass(frozen=True)
class Identity:
    model: str; family: str | None; rid: str
def identity_of(extract_dir: Path, relay_name: str) -> Identity     # the file's and the relay's alike

class Reading:
    def __init__(self, *, ip: str, relay_name: str, expected: Identity,
                 groups: Sequence[Group], dest: Path, accept_mismatch: bool = False)
    id: str                       # secrets.token_hex(6)
    extract_dir: Path             # dest / id
    def run(self, make_client=mms_files.default_client) -> None      # never raises
    def cancel(self) -> None
    def snapshot(self) -> dict
```

`snapshot()`:
```python
{"id", "ip", "stage": "connect" | "identify" | "files",
 "state": "running" | "mismatch" | "failed" | "cancelled" | "incomplete" | "done",
 "error": {"kind", "title", "text"} | None,
 "expected": {"model", "rid"}, "found": {"model", "rid"} | None, "matches": bool, "can_accept": bool,
 "rows": [{"key", "file", "label", "state": "wait" | "run" | "ok" | "bad" | "absent", "size", "note"}],
 "read": [group keys with state "ok"], "read_at": "HH:MM" | ""}
```
`done`: no row `bad`, at least one ok. `incomplete`: finished with a `bad` row, at least one ok. No row ok: `failed`.

A row is `absent` when the relay does not have the file; that alone does not make a reading `incomplete`.

Error copy (title / text):

| kind | title | text |
|---|---|---|
| unreachable | Sem conexão MMS com {ip}:102 | O relé não respondeu em 10 s. Confira o IP, o cabo e se a porta 102 está liberada. |
| refused | O equipamento em {ip} recusou a conexão MMS | Algo responde na porta 102, mas não aceita a conexão. Confira se o IP é mesmo o do relé. |
| services | O relé responde MMS, mas não entrega arquivos | Os serviços de arquivo MMS parecem desligados: ajuste EMMSFS da porta Ethernet. Nada foi lido. |
| no_settings | Este relé não entrega os ajustes por MMS | Ele responde e lista arquivos, mas nenhum é de ajustes. É assim no SEL-311C-1. Nada foi lido. |
| lost | A conexão com o relé caiu durante a leitura | Foram lidos {n} de {m} arquivos. Nada foi comparado. |
| other | O relé não pôde ser lido | the exception's text |

- [ ] **Step 1: Write the failing tests**

```python
def test_a_reading_lays_the_files_out_like_an_extracted_relay():
    assert (r.extract_dir / "Relays" / NAME / "SET_L1.TXT").read_bytes() == relay.files["/SETTINGS/SET_L1.TXT"]
    assert relay_meta(r.extract_dir, NAME)[0] == "411L"
    assert snap["state"] == "done" and snap["matches"] is True and snap["read"] == ["L1"]

def test_only_the_picked_files_the_index_and_the_identity_are_opened():
    assert relay.opened == ["/CFG.TXT", "/SETTINGS/SET_G1.TXT", "/SETTINGS/SET_L1.TXT"]

def test_the_identity_file_is_not_read_twice_when_it_was_picked():
    assert relay.opened.count("/SETTINGS/SET_G1.TXT") == 1

def test_without_cfg_txt_the_model_comes_from_the_identity_file():  # names in lower case in the listing
    assert snap["state"] == "done"

def test_another_rid_stops_before_any_group_is_read():
    assert (snap["state"], snap["can_accept"]) == ("mismatch", True)
    assert snap["found"] == {"model": "411L", "rid": "OUTRO"}
    assert "/SETTINGS/SET_L1.TXT" not in relay.opened

def test_an_accepted_mismatch_reads_on_and_says_so():               # state "done", matches False
def test_another_family_cannot_be_accepted():                       # a 751: can_accept False, even with accept_mismatch=True
def test_identity_ignores_case_and_outer_spaces():                  # "lt1 " == "LT1"

def test_a_refused_file_is_reported_and_the_others_go_on():
    assert rows["L2"]["state"] == "bad" and rows["L3"]["state"] == "ok"
    assert snap["state"] == "incomplete" and snap["read"] == ["L1", "L3"]

def test_a_group_the_relay_does_not_have_is_absent():
    assert rows["L6"] == {..., "state": "absent", "note": "o relé não tem este arquivo"}
    assert snap["state"] == "done" and "L6" not in snap["read"]

def test_a_relay_without_settings_files_says_so():                  # kind "no_settings", the 311C

def test_a_file_with_no_setting_in_it_is_bad_not_empty():           # Review Focus 1
    assert rows["L1"]["state"] == "bad"
    assert rows["L1"]["note"] == "formato não reconhecido: nenhum ajuste lido"

def test_a_connection_lost_midway_fails_the_whole_reading():        # Review Focus 2
    assert snap["error"]["kind"] == "lost"
    assert snap["error"]["text"] == "Foram lidos 1 de 3 arquivos. Nada foi comparado."

def test_services_off_names_the_setting():                          # every path and the root missing
def test_no_answer_names_the_address():                             # "cannot connect to ..."
def test_cancel_stops_at_the_next_chunk_and_closes():               # state "cancelled", client closed
def test_a_relay_name_with_spaces_and_accents(): ...                # Review Focus 4: "LT1_UPC1 LT SÃO JOÃO"
def test_a_path_from_the_relay_never_becomes_a_path_here():
    # the directory lists "/SETTINGS/../../SET_L1.TXT": the file is written under the catalogue's
    # name in Relays/<name>/ and nothing appears outside extract_dir
```

- [ ] **Step 2:** Run. Expected: all fail, no module.
- [ ] **Step 3: Implement.** One association for the whole reading, closed in a `finally`. Index: always `file_directory("/SETTINGS/")` (Task 1: the 751, 2414 and 2440 give no paths in `CFG.TXT`). Match to the catalogue by base name, ignoring case. A missing `/SETTINGS/` is `services` when the root is missing too, else `no_settings`. Write under `Group.file_basename`; `CFG.TXT` goes to `Misc/Cfg.txt`, and without one that file gets the `[INFO]` block of the identity file. Cancel: an `Event` checked between files and raised out of `get_file`'s `progress` callback. State is guarded by one lock; `snapshot()` returns copies. A listed size that differs from the bytes served is not an error.
- [ ] **Step 4:** Run the file, then `mypy` and `ruff`. Expected: pass. Commit: `Read a relay's settings files over MMS`.

---

### Task 6: Which IP to offer

**Files:**
- Create: `src/pacct/web/settings_compare/target.py`
- Test: `tests/test_settings_compare_target.py` (new)

**Interfaces:** Produces:

```python
FACTORY_IP = "192.168.1.2"
@dataclass(frozen=True)
class Target:
    ip: str; source: str            # "arquivo" | "scd" | ""
    options: tuple[str, ...]        # every SCD address of that IED, first one in `ip`
    file_ip: str; emmsfs: str       # "Y" | "N" | ""
def scd_addresses(doc: SclDocument) -> dict[str, tuple[str, ...]]       # IED -> IPs, document order
def emmsfs_of(relay_dir: Path) -> str                                   # set_p5.txt, else set_p1.txt
def choose(relay_name: str, file_ip: str, scds: Iterable[dict[str, tuple[str, ...]]],
           emmsfs: str = "") -> Target
```

- [ ] **Step 1: Write the failing tests**

```python
def test_the_files_own_address_wins_and_no_scd_is_opened():     # scds is a generator that raises
    assert (t.ip, t.source) == ("192.0.2.25", "arquivo")
def test_the_factory_address_is_replaced_by_the_scds():
    # relay "LT1_UPC1_GraphicalLogic", IED "LT1_UPC1" with two addresses
    assert (t.ip, t.source, t.options) == ("192.0.2.34", "scd", ("192.0.2.34", "198.51.100.34"))
def test_the_ied_name_has_to_end_where_the_word_ends():         # "LT1_UPC1" is not "LT1_UPC10 ..."
def test_two_ieds_that_fit_choose_neither():                    # ("", "")
def test_the_factory_address_without_an_scd_leaves_the_field_empty():
    assert (t.ip, t.source, t.file_ip) == ("", "", "192.168.1.2")
def test_emmsfs_is_read_from_the_ethernet_ports_file():         # SET_P5.TXT on a 411L, set_P1.txt on a 751
```

- [ ] **Step 2:** Run (fail), implement, run (pass). IED names compare ignoring case; after the name must come the end or a character that is not a letter or digit.
- [ ] **Step 3:** Commit: `Offer the relay's address from the file or the SCD`.

---

### Task 7: Routes

**Files:**
- Modify: `src/pacct/web/settings_compare/handler.py`, `state.py` (`readings`, `scd_ips` caches)
- Modify: `docs/HTTP-CONTRACT.md` (settings_compare table, "9 routes", totals), `tests/declared_routes.py`
- Test: `tests/test_web_routes_settings_compare_online.py` (new)

**Interfaces:** `build_settings_compare_handler(logger, sessions, make_client=mms_files.default_client)`.

| Method, path | Takes | Answers |
|---|---|---|
| POST `/online/target` | `{rdb_key, relay_name}` | 200 `Target` as a dict; 400 unknown relay |
| POST `/online/start` | `{rdb_key, relay_name, ip, groups, accept_mismatch}` | 202 `{id}`; 400 invalid IPv4, unknown relay, no known group |
| GET `/online/status` | `?id=` | 200 snapshot plus `"key"`: `"online-<id>"` once `done` or `incomplete`, else `None`; 404 unknown id |
| POST `/online/cancel` | `{id}` | 200 `{"ok": true}`; 404 unknown id |

- [ ] **Step 1: Write the failing tests:** the four routes' success and each refusal above; a malformed or incomplete body is 400, never a dropped connection; another session's id is 404; and

```python
def test_a_finished_reading_is_a_source_for_the_diff():
    # start -> status until done -> POST /diff with [{file ref}, {"rdb_key": key, "relay_name": NAME}]
    assert diff["relays"][1]["online"]["ip"] == "192.0.2.25"
def test_starting_again_cancels_the_reading_that_was_running():     # Review Focus 3
    assert status(first)["state"] == "cancelled"
def test_reading_again_shows_what_changed_on_the_relay():           # same relay, new value, second key
def test_the_online_source_never_shows_up_in_state():               # GET /state lists files only
def test_the_scd_is_parsed_once_per_file_and_only_when_needed():
```

- [ ] **Step 2:** Run (fail). Implement: the reading runs in a daemon thread under `self.sdir("online")`; on finish the thread calls `state.register_online`. SCDs come from the visitor's library, newest first, parsed lazily and cached by sha256.
- [ ] **Step 3:** Update the contract and the declared routes. Run the whole suite, `ruff`, `mypy`. Expected: pass.
- [ ] **Step 4:** Commit: `Serve the online reading to the comparator`.

---

### Task 8: Screens

**Files:** Modify `templates/index.html`, `static/js/settings_compare/index.js`, `src/pacct/web/themes/items.py` (the tool's description mentions the online relay, source "RDB / GRX + MMS")

**Interfaces:** Consumes Task 7's routes and Task 3's `online`, `ONLY_FILE`, `ONLY_ONLINE`.

- [ ] **Step 1: Markup and CSS.** Bring the bar, the reading view, the context line, the shared column grid and notes 4 and 5 over from the mockup. Leave out the bottom ribbon and everything named `MOCK`. Comparing files keeps three steps; comparing online has four.
- [ ] **Step 2: Step 1's bar.** Marking one relay fills the field with the file's IP at once, then asks `/online/target`. An answer for a relay no longer marked is dropped; a field the user has typed in is never written (Review Focus 5). New hints beside the mockup's:
  - waiting: "Procurando o IP no SCD do projeto…"
  - from the SCD: "IP do SCD do projeto. O arquivo traz o de fábrica (192.168.1.2)."; a second address adds the button "Usar {ip}"
  - factory, no SCD: "O arquivo traz o IP de fábrica (192.168.1.2). Digite o do relé, ou ponha o SCD no projeto."
  - a 311C: "O SEL-311C não entrega os ajustes por MMS." as a warning; the button stays enabled, since only the R509 was measured
  - `emmsfs == "N"`: " No arquivo, EMMSFS = N." added after whichever hint is showing. It warns and never disables the button
- [ ] **Step 3: Reading view.** `startRead` posts `/online/start` and polls `/online/status` every 400 ms, drawing rows from the snapshot. `done` goes to the diff by itself, and a status line names the files the relay does not have. `incomplete` stops with "{n} arquivos não foram lidos" and the buttons "Comparar os {m} lidos" and "Tentar de novo". `mismatch` and `failed` use the mockup's panel with the server's texts. Leaving the view cancels.
- [ ] **Step 4: Diff.** Column title "Relé online", under it the IP and time, plus the model and RID when `matches` is false. Pills "SÓ NO ARQUIVO" and "SÓ NO RELÉ" replace FALTANTE online and do not exist between files. A tab's number leaves one-sided settings out; its tooltip gives both counts.
- [ ] **Step 5: Check in the browser** with the `web-check` skill, in the three themes and at 760 px, against a small script (outside the repository) that serves the dashboard with a fake relay client: file × file unchanged; IP from file, from SCD, factory without SCD, invalid; typing during the SCD lookup; done, incomplete, mismatch accepted and refused, no answer, services off, cancel, read again. Console clean.
- [ ] **Step 6:** Run the suite. Commit: `Compare a relay with the device online`.

---

### Task 9: Real relays, notes and release

**Files:** Modify `docs/ENGINEERING-NOTES.md`, `requirements.txt` and `pyproject.toml` (`SELlib>=3.4.0`, identical), `VERSION` (`1.19.0`)

- [ ] **Step 1:** In the real app, compare the same 411L and 487E-5 of the spec's test with their files, then one of each model Task 1 could read. Expected for the 411L: 17,448 equal settings, as in the test; every other number explained.
- [ ] **Step 2:** Add the engineering note: the relay's file spelling, `CFG.TXT`, the IP rule, why letter case is handled here and not in `sellib`, the measured times, the models not verified.
- [ ] **Step 3:** Run the `check` skill in `pac-ct`, and `sellib`'s suite. Commit both repositories.
- [ ] **Step 4: Ask before each:** push `sellib`, PR, merge, tag `v3.4.0`; confirm 3.4.0 installs from PyPI in a clean venv. Then the pins and the version, push `pac-ct`, PR. Release notes in Portuguese.
