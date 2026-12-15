"""The relay's Sequential Events Recorder, read as a FILE over MMS.

The GLV shows a relay's logic; this is the other half of what a commissioning
engineer watches while testing -- the relay's own record of what changed and
when. It is read through MMS file services, on a connection of its own to port
102, and never through the diagram's link:

- it does not touch the diagram's telnet, which is one stream that a second
  conversation would have to pause (the way bit discovery does);
- it works the same for a telnet diagram, an MMS one and a disconnected one,
  because it needs nothing the diagram holds except the relay's IP.

Two files carry the same records: `CSER.TXT` (Compressed ASCII: quoted fields,
a checksum on every line) and `SER.TXT` (the `SER` command's report). CSER is
read where there is one. Measured read-only on the 12 relays of one station
that serve them, every record read checked against the relay's own report:

| Model | File | Order | Date and time |
|---|---|---|---|
| 411L R133 | CSER | newest first | numeric columns, MSEC + USEC |
| 2440 R301 | CSER | oldest first | numeric columns, MSEC + USEC |
| 2414 R502 | CSER | oldest first | numeric columns, MSEC in TENTHS of a ms |
| 751 R500 | CSER | oldest first | text, in the order of the DATE_F setting |
| 311C-1 R509 | SER only | oldest first | text, two-digit year, DATE_F order |

(That station's 487E-5 and 401 all have `EMMSFS = N`: no file was seen on them.)

- **Every one refuses a FileOpen at a non-zero `initialPosition`** with
  `file-access-denied`, while position 0 opens every time. So "read only the
  end" is not available. On a newest-first file reading the START is the same
  thing; an oldest-first one has to be read whole on every refresh, which took
  0.1 to 0.3 s on the 311C, 0.6 s on the 2414, 0.1 to 1.2 s on the 751 and 3.2
  to 3.8 s on the 2440.
- **Record number 1 is always the latest event**, whichever end of the file it
  is at, and that is how the order is told: by the first row, never by model.
- A file that is not there answers `file/duplicate-filename`, not
  `file-non-existent`. The latter is what a relay with its file services off
  answers, to everything, the root directory included.

**A refresh reads until it reaches the newest record it already holds.**
Stopping at a fixed amount would be wrong: one fault can write hundreds of
records between two refreshes, and any cut-off would drop the oldest of them
without a trace. The anchor is the record's identity -- everything on its row
but the number, exactly as the relay wrote it -- and never the number, because
every number shifts when an event arrives. No two of a relay's records shared
that identity, in 6,827 records of 12 relays. Nor is the file's order ever
sorted by time: a relay whose clock is set back writes records that go
backwards (a 2440 does it by 80 s after every power-up), and the order it
recorded them in is the true one.

When the anchor is not in the file at all, the relay no longer has it: more
than a buffer's worth of events arrived since the last read, or someone
cleared the SER. Both lose events on the relay itself, which no reader can
recover, so the batch is kept and its oldest record is marked as following a
gap rather than presented as continuous.

Each line of CSER.TXT ends in a checksum, `"XXXX"`: the sum of the line's
bytes up to and including the comma before it, modulo 65536 (every line of
every file measured verified). A line that fails it is dropped and counted,
never guessed at. And a file whose layout is not recognised is an ERROR: read
as an empty SER it would tell the engineer that nothing happened.
"""

from __future__ import annotations

import csv
import datetime
import re
import threading
import time
from dataclasses import dataclass

from py61850 import FileTransfer
from py61850.errors import Iec61850Error, MmsError

CSER_PATH = "/REPORTS/CSER.TXT"
SER_PATH = "/REPORTS/SER.TXT"
MMS_PORT = 102
SOCKET_TIMEOUT = 10.0
# Two panels asking for the same relay within this long share one read: the
# second request waits on the lock and finds a result too fresh to repeat.
MIN_REREAD_S = 1.0
# Per relay, for the life of the process. A day of commissioning is a few
# hundred to a few thousand records; past this the oldest leave.
MAX_RECORDS = 5000

_CHECKSUM_RE = re.compile(rb'^(.*,)"([0-9A-Fa-f]{4})"\s*$')
_REPORT_HEAD_RE = re.compile(r"^\s*#\s+DATE\s+TIME\s+ELEMENT\s+STATE\s*$", re.I)
_REPORT_ROW_RE = re.compile(
    r"^\s*(\d+)\s+(\d+[/-]\d+[/-]\d+)\s+(\d+:\d+:\d+(?:\.\d+)?)\s+(\S.*?)\s*$")
_REPORT_CLOCK_RE = re.compile(r"\bDate:\s*(\d+[/-]\d+[/-]\d+)")


class SerError(Exception):
    """A failure already in the words the panel shows."""


# -- one record ----------------------------------------------------------------

@dataclass(frozen=True)
class Row:
    """A record as the relay wrote it: its number, and everything else."""
    number: int
    fields: tuple[str, ...]


@dataclass(frozen=True)
class SerRecord:
    key: tuple[str, ...]            # `Row.fields`: what identifies the record
    date: datetime.date | None      # None: the order of the numbers is unknown
    date_text: str
    time: str                       # HH:MM:SS
    fraction: str                   # the digits after the second, as many as came
    element: str
    state: str

    def as_dict(self, seq: int, gap: bool) -> dict:
        # Four decimals at most, as the relays print their own SER report; the
        # microseconds some add go in `stamp` for whoever needs them.
        short = f".{self.fraction[:4]}" if self.fraction else ""
        whole = f".{self.fraction}" if self.fraction else ""
        return {
            "seq": seq,
            "date": self.date.strftime("%d/%m/%Y") if self.date else self.date_text,
            "time": self.time + short,
            "stamp": (f"{self.date.isoformat() if self.date else self.date_text} "
                      f"{self.time}{whole}"),
            "element": self.element,
            "state": self.state,
            "gap": gap,
        }


# -- which number is the month -------------------------------------------------

_ORDERS = {"YMD": (0, 1, 2), "MDY": (2, 0, 1), "DMY": (2, 1, 0)}   # y, m, d


def _today() -> datetime.date:
    return datetime.date.today()


def _as_date(text: str, order: str) -> datetime.date | None:
    parts = re.split(r"[/-]", text)
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    y, m, d = (parts[i] for i in _ORDERS[order])
    if len(m) > 2 or len(d) > 2:
        return None                         # the four-digit one is the year
    try:
        return datetime.date(int(y) + (2000 if len(y) <= 2 else 0), int(m), int(d))
    except ValueError:
        return None


def possible_orders(texts) -> list[str]:
    """The orders in which every one of these is a date."""
    return [o for o in _ORDERS if all(_as_date(t, o) for t in texts)]


def date_order(texts, clock: str, today: datetime.date) -> str | None:
    """`YMD`, `MDY` or `DMY` -- or None when nothing settles it.

    It is the relay's DATE_F setting and not a property of its model: two
    2440s of one station were measured printing it in opposite orders. A day
    past the 12th anywhere in the file settles it; failing that, the relay's
    own clock does, read as the one date that is today, give or take the day a
    clock kept in UTC can be off. A clock that is neither settles nothing.
    """
    possible = possible_orders(set(texts) | ({clock} if clock else set()))
    if len(possible) == 1:
        return possible[0]
    if clock:
        near = [o for o in possible
                if (said := _as_date(clock, o)) and abs((said - today).days) <= 1]
        if len(near) == 1:
            return near[0]
    return None


# -- the two files -------------------------------------------------------------

class _Reader:
    """Turns a file's bytes into rows, line by line, as they arrive.

    Fed chunk by chunk: a FileRead ends wherever the PDU does, so a line can
    straddle two chunks and only complete lines are parsed. Lines end in CRLF
    on some models and in LF on others.
    """

    def __init__(self):
        self._rest = b""
        # Name -> index in `Row.fields`. None until the header line is seen,
        # and no line is a record before that: the 2440's second line starts
        # with its serial number, all digits, as a record does.
        self.columns: dict[str, int] | None = None
        self.preamble = ""
        self.bad_lines = 0

    def feed(self, chunk: bytes, last: bool = False) -> list[Row]:
        lines = (self._rest + chunk).split(b"\n")
        self._rest = b"" if last else lines.pop()
        rows = [self._line(line.rstrip(b"\r")) for line in lines if line.strip()]
        return [row for row in rows if row is not None]

    def _line(self, line: bytes) -> Row | None:
        raise NotImplementedError


class CserReader(_Reader):
    """CSER.TXT: SEL Compressed ASCII."""

    def _line(self, line: bytes) -> Row | None:
        m = _CHECKSUM_RE.match(line)
        if m is None or sum(m.group(1)) & 0xFFFF != int(m.group(2), 16):
            self.bad_lines += 1
            return None
        # latin-1 decodes any byte, so a stray one in an alias is shown rather
        # than taking the whole read down.
        text = m.group(1).decode("latin-1")[:-1]
        fields = [f.strip() for f in next(csv.reader([text]))]
        if self.columns is None:
            if fields[0].upper() in ("#", "REC_NUM"):
                self.columns = {name.upper(): i for i, name in enumerate(fields[1:])}
            else:
                self.preamble += text + "\n"
            return None
        if not fields[0].isdigit():
            self.bad_lines += 1
            return None
        return Row(int(fields[0]), tuple(fields[1:]))


class ReportReader(_Reader):
    """SER.TXT: the `SER` command's report, columns padded with spaces.

    An element and its state are told apart by the run of spaces between them;
    a relay message ("SER archive cleared") has no state and only single ones.
    """

    def _line(self, line: bytes) -> Row | None:
        text = line.decode("latin-1")
        if self.columns is None:
            if _REPORT_HEAD_RE.match(text):
                self.columns = {"DATE": 0, "TIME": 1, "ELEMENT": 2, "STATE": 3}
            else:
                self.preamble += text + "\n"
            return None
        m = _REPORT_ROW_RE.match(text)
        if m is None:
            self.bad_lines += 1
            return None
        return Row(int(m.group(1)),
                   (m.group(2), m.group(3), *re.split(r"\s{2,}", m.group(4), maxsplit=1)))


_READERS: dict[str, type[_Reader]] = {CSER_PATH: CserReader, SER_PATH: ReportReader}


@dataclass
class ReadResult:
    path: str
    reader: _Reader
    rows: list[Row]          # newest first, all newer than the anchor
    dates: set[str]          # every DATE text that went by, new or not
    found_anchor: bool
    nbytes: int


def read_newer_than(client, path: str, anchor: tuple | None) -> ReadResult:
    """Read `path` until the record `anchor` names, or the end.

    On a newest-first file the read stops, and the file is closed, as soon as
    the anchor is seen: what follows it is what is already held. On an
    oldest-first one what is new comes last, so it is read to the end.
    """
    reader = _READERS[path]()
    frsm, _size = client.file_open(path, 0)
    rows: list[Row] = []
    nbytes = 0
    newest_first = True
    found = False
    try:
        while not found:
            chunk, more = client.file_read(frsm)
            nbytes += len(chunk)
            for row in reader.feed(chunk, last=not more):
                if not rows:
                    newest_first = row.number == 1
                if newest_first and row.fields == anchor:
                    found = True
                    break
                rows.append(row)
            if not more:
                break
    finally:
        try:
            client.file_close(frsm)
        except Iec61850Error:
            # The association is concluded right after, which frees the handle
            # on the relay anyway; the records already read are good.
            pass
    if reader.columns is None:
        raise SerError(f"formato de {path} não reconhecido neste relé: "
                       f"nenhum registro foi lido")
    at = reader.columns.get("DATE")
    dates = set() if at is None else {r.fields[at] for r in rows}
    if not newest_first:
        rows.reverse()
        for i, row in enumerate(rows):
            if row.fields == anchor:
                found = True
                del rows[i:]
                break
    return ReadResult(path, reader, rows, dates, found, nbytes)


def build_records(result: ReadResult, order: str | None) -> list[SerRecord]:
    """The rows as records, newest first. One that does not fit the columns
    the file itself declared is counted as a bad line and left out."""
    cols = result.reader.columns or {}
    # MSEC with no USEC beside it counts tenths of a millisecond on the 2414
    # (2012 is .2012 in its own report). A value past 999 gives it away; the
    # model covers a SER too short to hold one.
    tenths = "USEC" not in cols and "MSEC" in cols and (
        "SEL-2414" in result.reader.preamble
        or any(len(r.fields) > cols["MSEC"] and len(r.fields[cols["MSEC"]]) > 3
               for r in result.rows))
    out = []
    for row in result.rows:
        try:
            out.append(_build(row.fields, cols, tenths, order))
        except (KeyError, IndexError, ValueError):
            result.reader.bad_lines += 1
    return out


def _build(f: tuple[str, ...], cols: dict[str, int], tenths: bool,
           order: str | None) -> SerRecord:
    date: datetime.date | None
    if "DATE" in cols:
        date_text = f[cols["DATE"]]
        date = _as_date(date_text, order) if order else None
        clock, _, fraction = f[cols["TIME"]].partition(".")
    else:
        y, mo, d, h, mi, s = (int(f[cols[n]]) for n in
                              ("YEAR", "MONTH", "DAY", "HOUR", "MIN", "SEC"))
        date = datetime.date(y, mo, d)
        date_text = date.isoformat()
        clock = f"{h:02d}:{mi:02d}:{s:02d}"
        fraction = ""
        if "MSEC" in cols:
            fraction = f"{int(f[cols['MSEC']]):0{4 if tenths else 3}d}"
        if "USEC" in cols:
            fraction += f"{int(f[cols['USEC']]):03d}"
    at = cols["STATE"]
    # The 751 leaves the STATE of a relay message out altogether.
    return SerRecord(f, date, date_text, clock, fraction,
                     f[cols["ELEMENT"]], f[at] if at < len(f) else "")


# -- one conversation with the relay -------------------------------------------

def _is_missing(e: Exception) -> bool:
    text = str(e)
    return "duplicate-filename" in text or "non-existent" in text


def read_ser(client, known_path: str | None, anchor: tuple | None) -> ReadResult:
    """Read whichever of the two files this relay has, the one it had last
    time first. A refused FileOpen leaves the association good for the next."""
    for path in sorted(_READERS, key=lambda p: p != known_path):
        try:
            return read_newer_than(client, path, anchor)
        except MmsError as e:
            if not _is_missing(e):
                raise
    try:
        client.file_directory(None)
    except MmsError as e:
        if _is_missing(e):
            raise SerError("o relé responde MMS, mas não serve nenhum arquivo: "
                           "os serviços de arquivo MMS parecem desligados "
                           "(ajuste EMMSFS da porta Ethernet)") from e
        raise
    raise SerError(f"o relé não tem {CSER_PATH} nem {SER_PATH}")


def relay_clock(client) -> str:
    """The date the relay says it is, off the header of its SER report."""
    try:
        frsm, _size = client.file_open(SER_PATH, 0)
        try:
            chunk, _more = client.file_read(frsm)
        finally:
            client.file_close(frsm)
    except MmsError:
        return ""
    m = _REPORT_CLOCK_RE.search(chunk.decode("latin-1"))
    return m.group(1) if m else ""


def explain(e: Exception, ip: str, port: int) -> str:
    """The failure in words a commissioning engineer can act on."""
    text = str(e)
    if isinstance(e, SerError):
        return text
    if "file-access-denied" in text:
        return ("o relé recusou a leitura do SER (file-access-denied): os "
                "serviços de arquivo MMS podem estar desabilitados nos ajustes "
                "da porta Ethernet")
    if text.startswith("cannot connect"):
        return f"sem conexão MMS com {ip}:{port} ({text.split(': ', 1)[-1]})"
    if "expected CC" in text:
        # A COTP disconnect where the confirm should be: something listens on
        # 102 and will not have us (measured on an RTAC).
        return f"o equipamento em {ip}:{port} recusou a conexão MMS"
    return f"MMS {ip}:{port}: {text}"


def _default_client(ip: str, port: int):
    return FileTransfer(ip, port, timeout=SOCKET_TIMEOUT)


class SerLog:
    """One relay's SER as this process has read it, oldest first, numbered.

    `seq` is this process's own numbering -- it only grows -- so a panel asks
    for what came after the last one it showed. It has nothing to do with the
    relay's record number, which shifts with every event.
    """

    def __init__(self, ip: str, port: int, logger, make_client=None):
        self.ip = ip
        self.port = port
        self.logger = logger
        self._make_client = make_client or _default_client
        # Held for the whole read: one conversation with the relay at a time,
        # and a payload is never built from a half-merged list.
        self._lock = threading.Lock()
        self._items: list[tuple[int, SerRecord, bool]] = []   # (seq, rec, gap)
        self._keys: set = set()
        self._seq = 0
        self._last_ok: float | None = None      # monotonic
        self._last_read: dict = {}
        # What the relay turned out to have, so the next read goes straight to
        # it: which of the two files, and which order it writes a date in.
        self._path: str | None = None
        self._order: str | None = None
        self.error = ""

    def refresh(self) -> None:
        """Read what the relay has that this log does not. Never raises: a
        failure is `self.error`, and the records read before it stay."""
        with self._lock:
            now = time.monotonic()
            if self._last_ok is not None and now - self._last_ok < MIN_REREAD_S:
                return
            anchor = self._items[-1][1].key if self._items else None
            client = self._make_client(self.ip, self.port)
            t0 = time.monotonic()
            try:
                client.connect()
                result = read_ser(client, self._path, anchor)
                self._path = result.path
                raw_dates = not self._settle_dates(client, result)
                records = build_records(result, self._order)
            except (Iec61850Error, OSError, SerError) as e:
                self.error = explain(e, self.ip, self.port)
                self.logger.warning("[glv] SER %s: %s", self.ip, e)
                return
            finally:
                try:
                    client.close()
                except Exception:
                    pass
            elapsed = time.monotonic() - t0
            self._merge(records, gap=anchor is not None and not result.found_anchor)
            self.error = ""
            self._last_ok = time.monotonic()
            self._last_read = {
                "at": time.strftime("%H:%M:%S"),
                "ms": round(elapsed * 1000),
                "bytes": result.nbytes,
                "new": len(records),
                "bad_lines": result.reader.bad_lines,
                "gap": anchor is not None and not result.found_anchor,
                "raw_dates": raw_dates,
            }
            if result.reader.bad_lines:
                self.logger.warning("[glv] SER %s: %d linha(s) ilegivel(is) "
                                    "descartada(s)", self.ip,
                                    result.reader.bad_lines)

    def _settle_dates(self, client, result: ReadResult) -> bool:
        """Find the order this relay writes a date in. False when the file
        writes it as text and nothing says which number is the month: the
        panel then shows the relay's own text, and says so."""
        if not result.dates:
            return True
        if self._order in possible_orders(result.dates):
            return True
        m = _REPORT_CLOCK_RE.search(result.reader.preamble)
        clock = m.group(1) if m else ""
        self._order = date_order(result.dates, clock, _today())
        if self._order is None and not clock:
            self._order = date_order(result.dates, relay_clock(client), _today())
        return self._order is not None

    def _merge(self, records: list[SerRecord], gap: bool) -> None:
        # Oldest first, so the numbering runs in the order things happened.
        fresh = [r for r in reversed(records) if r.key not in self._keys]
        for i, rec in enumerate(fresh):
            self._seq += 1
            self._items.append((self._seq, rec, gap and i == 0))
            self._keys.add(rec.key)
        excess = len(self._items) - MAX_RECORDS
        if excess > 0:
            for _seq, rec, _gap in self._items[:excess]:
                self._keys.discard(rec.key)
            del self._items[:excess]

    def payload(self, after: int) -> dict:
        """What came after `after`, newest first. A client whose `after` is
        ahead of this log (the process restarted under it) gets everything,
        with `reset` set so it throws its own copy away."""
        with self._lock:
            reset = after > self._seq
            since = 0 if reset else after
            records = [rec.as_dict(seq, gap)
                       for seq, rec, gap in reversed(self._items) if seq > since]
            return {
                "ip": self.ip,
                "records": records,
                "last_seq": self._seq,
                "total": len(self._items),
                "reset": reset,
                "read": dict(self._last_read),
            }


class SerRegistry:
    """The process's `ip -> SerLog`. The SER is the relay's, so two diagrams
    of one relay -- or two visitors -- read and show the same log."""

    def __init__(self, logger, make_client=None):
        self.logger = logger
        self._make_client = make_client
        self._logs: dict[str, SerLog] = {}
        self._lock = threading.Lock()

    def log_for(self, ip: str, port: int = MMS_PORT) -> SerLog:
        key = f"{ip}:{port}"
        with self._lock:
            log = self._logs.get(key)
            if log is None:
                log = SerLog(ip, port, self.logger, self._make_client)
                self._logs[key] = log
            return log
