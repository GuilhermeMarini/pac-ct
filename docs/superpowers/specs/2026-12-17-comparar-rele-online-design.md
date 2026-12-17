# Comparador de Ajustes — compare one relay with the device online

*2026-12-17 — design, approved the same day*

## Intent

The comparator answers "do these relays in the file agree with each other?".
During commissioning the question is a different one: "does the relay in the
panel have what the file says?". Today that means reading the relay with
QuickSet, saving an RDB and loading it here.

With one relay marked, the comparator offers to compare it with the device at an
IP address: pick the groups, read those files from the relay over MMS, and see
them in the same table the file comparison uses.

The screens are in `mockups/12-comparar-rele-online.html`, reviewed and agreed.

## What was measured

Read-only over port 102, on relays of one station, 2026-12-17.

| | 411L R133 | 487E-5 R411 | 751 R500 | 2414 R502 | 2440 R301 | 311C-1 R509 |
|---|---|---|---|---|---|---|
| Settings files served | 41 | 40 | 18 | 13 | 11 | **none** |
| Time to read them all, with `CFG.TXT` | 33 s | 24 s | 4.5 s | 0.5 s | 1.4 s | — |
| Groups paired with the file | 39 of 39 | 40 of 40 | 18 of 25 | 13 of 15 | 11 of 11 | — |
| Names | quoted | quoted | bare | bare | bare | — |
| `[IOBOARDS]` before the data | yes | yes | no | no | no | — |
| Paths in `CFG.TXT` `[CLASSES]` | yes | yes | no | no | no | no `CFG.TXT` |

- **The SEL-311C-1 does not serve its settings over MMS.** It answers and lists
  51 files, but its own index (`CFG.XML`) declares a single settings class,
  `SET_61850.CID`, and `/SETTINGS/` does not exist. The comparison cannot be
  offered for it; the screen says so.
- **The directory `/SETTINGS/` is the one index all the others share** (0.1 to
  0.9 s). `CFG.TXT` is only used for the model. The directory may overstate a
  size (2796 listed, 2321 served, file complete), so a size mismatch alone must
  not be reported as a failure.
- **A relay may lack groups the file has:** ports that are not fitted, `HMI`,
  `E1`..`E3` on the 751. Absent is not a failure to read.
- **The 4xx do not write their files like an RDB.** Names are quoted
  (`"OUT201","TPA1 ..."`, `"EMMSFS",Y`) and an `[IOBOARDS]` block comes before
  the data. Read as they come, every one of 38,313 settings shows as FALTANTE.
  With the names unquoted, 17,448 are equal. The `[IOBOARDS]` block by itself
  adds 78 false FALTANTE.
- **The file's IP is often not the relay's.** In the station's RDB 18 of 30
  entries carry the factory address `192.168.1.2`. Matching the entry name to
  the IED name in the SCD gave a single IED for 28 of 30. The 10 of those with a
  real address in the file agree with the SCD; the other 18 have only the SCD's.
- **`EMMSFS` in the file does not say what the relay does.** The 487E-5 and the
  2414 have `N` in the file and `Y` in the relay, and served everything.
- **The 751 rewrites the numbers inside an equation** with four decimals
  (`SC02 * 1.00` comes back as `SC02 * 1.0000`): 20 of its 26 DIFERENTE.

## Goals

- Compare one relay of an RDB or GRX with the device online, for the groups the
  user picks.
- Never compare with the wrong relay without the user having accepted it.
- Read only what was picked, and show progress; cancel works between files.

## Non-goals

- Writing anything to a relay. Only FileDirectory, FileOpen, FileRead, FileClose.
- Comparing several relays with their devices in one go.
- Keeping what was read in the project library, or exporting it as an RDB.
- Relays with MMS file services off, and the 311C. The screen says why.

## Approaches

1. **Lay the relay's files out like an extracted RDB relay, in the session's
   temporary folder** (`Relays/<name>/SET_*.TXT`, `Misc/Cfg.txt`), and give that
   folder to the existing comparison. *Chosen.* The test ran this way on
   both relays, with a script standing in for the sellib change below.
2. Save the reading in the project library as one more source. Same comparison,
   but it outlives the session, and a dated reading of a live relay would sit
   among the station's files. The request was for a temporary folder.
3. Read by FTP or telnet. Would reach relays with `EMMSFS = N`, but needs
   passwords and a second transport. A separate piece of work if it is missed.

## Design

### sellib (3.4.0, released first)

- `parse_settings_file` accepts a quoted name, and ignores the lines of
  `[IOBOARDS]`, which also must not become `ParsedSettings.section`.
- The relay's IP is read for 2414 and 2440 too (`IPADDR` in `set_P1.txt`). It is
  left blank today.

Fixed in the parser, not by rewriting the files in `pac-ct`: the files stay as
the relay sent them, and anything else that reads a relay's file benefits.

### pac-ct

**`settings_compare/online.py`** (new) reads the relay and knows nothing of HTTP:

1. Connect with `FileTransfer(ip, 102, timeout=10)`, as `glv/ser.py` does.
2. Read `/CFG.TXT` for the model, list `/SETTINGS/` and match the names to the
   group catalogue, ignoring case.
3. Read the group file that carries `RID` and compare model and RID with the
   file's. Different family: stop. Different model or RID: stop and ask.
4. Read the files of the picked groups, one at a time, on one connection. A file
   that fails is reported on its own line and the others go on.
5. Write them under `self.sdir(...)/<reading>/Relays/<name>/`. It goes with the
   session, and `cache/` is already ignored by git.

Reading again makes a new folder, so the comparison's cache cannot serve the
previous reading.

**Routes**, each in `docs/HTTP-CONTRACT.md` and `tests/declared_routes.py`:
start a reading, its progress, cancel it. The result is one more source for the
existing `/diff`.

**IP field**, in this order: the file's IP, unless it is the factory one; the
SCD's, when one is open in the project and exactly one IED name starts the
relay's name; otherwise empty. The hint under the field says where it came from.
An IED with two addresses offers both.

**Table**: the same, with the columns "arquivo" and "Relé online". Two changes:

- FALTANTE is worded "só no arquivo" or "só no relé" and has its own count. The
  relay sends settings that QuickSet leaves out and the reverse: 164 on the
  411L, against 24 that differ, 10 of those only in letter case.
- A value that differs only in upper and lower case (`Auto`/`AUTO`, `mi`/`MI`)
  becomes EQUIVALENTE, and so does an equation whose numbers are the same with
  other decimals. This also applies between files.

**Messages** in Portuguese, one per cause: no answer at the IP, MMS refused,
file services off (`EMMSFS`), another relay at the IP, connection lost midway.
The warning for `EMMSFS = N` in the file informs and does not block.

## Tests

- sellib: a quoted-name file with `[IOBOARDS]`, hand-written in the relay's
  format, gives the same settings as its RDB form; 2414 and 2440 IP.
- pac-ct: reading against a fake `FileTransfer` (complete, one file failing,
  other RID, other family, services off, cancelled); routes; IP order.
- No real station file enters the repository.
- Before release: the finished tool on a 411L, a 487E-5, a 751, a 2414 and a 2440.

## Order

sellib 3.4.0 to PyPI, then the pin in `requirements.txt` and `pyproject.toml`,
then the `pac-ct` branch.

## Left to the builder

Route names, the shape of the progress payload, how the front end splits the new
step from the existing three.
