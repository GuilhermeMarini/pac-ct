"""The GLV's SER panel: reading the relay's SER file over MMS, and the route.

The relay is a fake that serves the file in a layout measured on a real one, in
chunks of a chosen size, the way MMS FileRead hands it over. Most tests use the
SEL-411L's -- Compressed ASCII, newest record first, a checksum on every line;
the other families (2440, 2414, 751, 311C) each write it differently and have
their own section.
What these tests pin is what the panel promises the engineer: a refresh reads
until it reaches the newest record it already has, however many came in
between, and says so when the relay no longer has that record.
"""

from __future__ import annotations

import datetime
import logging

import pytest
from py61850.errors import MmsError, TransportError

from pacct.web.glv import ser as S
from pacct.web.glv.diagram import GlvDiagram
from pacct.web.glv.handler import GlvDefaults, build_glv_handler
from pacct.web.glv.transport import SCAN_TELNET
from tests.web_harness import build

_LOG = logging.getLogger("test")


# -- a relay's CSER.TXT ---------------------------------------------------------

def _line(body: str, eol=b"\r\n") -> bytes:
    raw = body.encode("latin-1")
    return raw + f'"{sum(raw) & 0xFFFF:04X}"'.encode() + eol


def _event(n: int) -> tuple:
    """Event number `n`: later `n`, later time. (month, day, year, h, m, s,
    msec, usec, element, state)."""
    return (12, 14, 2026, 10 + n // 3600, (n // 60) % 60, n % 60, 490, 600,
            f"EVENTO {n:04d}", f"PSV{n % 64:02d} - {n % 2}")


def cser(events_newest_first, header=True) -> bytes:
    out = b""
    if header:
        out += _line('"RID","SID","FID",')
        out += _line('"RELE1","SE TESTE","SEL-411L-R133-V2-Z022004-D20251103",')
        out += _line('"#","MONTH","DAY","YEAR","HOUR","MIN","SEC","MSEC","USEC",'
                     '"ELEMENT","STATE",')
    for i, (mo, d, y, h, mi, s, ms, us, el, st) in enumerate(events_newest_first, 1):
        out += _line(f'{i},{mo},{d},{y},{h},{mi},{s},{ms},{us},"{el}","{st}",')
    return out


class FakeRelay:
    """Holds the relay's SER (event numbers, newest first) and counts what the
    reader does to it."""

    def __init__(self, newest_first, chunk=4096, files=None):
        self.events = list(newest_first)
        self.chunk = chunk
        # path -> function of the event numbers, newest first, to bytes
        self.files = files if files is not None else {
            S.CSER_PATH: lambda ns: cser([_event(n) for n in ns])}
        self.opened = []
        self.fail = None
        self.connects = self.reads = self.files_closed = self.closes = 0
        self.addr = None
        # What the 411L and the 311C answer for a file they do not have.
        self.missing = "file/duplicate-filename (invoke 1)"
        self.serves_files = True

    def record(self, *ns):
        """New events arrive: they go on top, and the buffer keeps 1000."""
        self.events = list(reversed(ns)) + self.events
        del self.events[1000:]

    def client(self, ip, port):
        self.addr = (ip, port)
        return _FakeClient(self)


class _FakeClient:
    def __init__(self, relay):
        self.relay = relay
        self.data = b""
        self.pos = 0

    def connect(self):
        self.relay.connects += 1
        if self.relay.fail is not None:
            raise self.relay.fail

    def file_open(self, name, initial_position=0):
        assert initial_position == 0, "every model measured refuses any other"
        self.relay.opened.append(name)
        if name not in self.relay.files:
            raise MmsError(self.relay.missing)
        self.data = self.relay.files[name](self.relay.events)
        self.pos = 0
        return 7, len(self.data)

    def file_read(self, frsm):
        self.relay.reads += 1
        chunk = self.data[self.pos:self.pos + self.relay.chunk]
        self.pos += len(chunk)
        return chunk, self.pos < len(self.data)

    def file_directory(self, path=None):
        if not self.relay.serves_files:
            raise MmsError("file/file-non-existent (invoke 3)")
        return []

    def file_close(self, frsm):
        self.relay.files_closed += 1

    def close(self):
        self.relay.closes += 1


def _log(relay):
    return S.SerRegistry(_LOG, make_client=relay.client).log_for("192.0.2.10")


def _refresh(log):
    """`refresh` refuses to read twice within MIN_REREAD_S; a test that means
    "the next refresh" says so instead of sleeping."""
    log._last_ok = None
    log.refresh()


# -- the 411L's layout ---------------------------------------------------------

def _served(data, path=S.CSER_PATH, chunk=4096):
    """The log of a relay that serves exactly `data`, after one read."""
    log = _log(FakeRelay([], chunk=chunk, files={path: lambda _ns: data}))
    log.refresh()
    return log


def test_a_record_reads_as_the_relay_prints_it():
    (d,) = _served(cser([_event(5)])).payload(0)["records"]
    assert d["date"] == "14/12/2026"
    # Four decimals, as the relay's own SER report: 490 ms + 600 us -> .4906
    assert d["time"] == "10:00:05.4906"
    assert d["stamp"] == "2026-12-14 10:00:05.490600"
    assert (d["element"], d["state"]) == ("EVENTO 0005", "PSV05 - 1")


def test_a_line_whose_checksum_fails_is_dropped_and_counted():
    good = cser([_event(2), _event(1)])
    p = _served(good.replace(b"EVENTO 0002", b"EVENTO 0009")).payload(0)
    assert [r["element"] for r in p["records"]] == ["EVENTO 0001"]
    assert p["read"]["bad_lines"] == 1


def test_a_line_cut_between_two_chunks_reads_the_same():
    data = cser([_event(n) for n in range(30, 0, -1)])
    whole = _served(data).payload(0)["records"]
    assert _served(data, chunk=7).payload(0)["records"] == whole
    assert len(whole) == 30


def test_the_columns_come_from_the_header_line():
    """A firmware without USEC still reads, as whole milliseconds -- the
    column is looked up by name, not assumed by position."""
    body = (_line('"#","MONTH","DAY","YEAR","HOUR","MIN","SEC","MSEC",'
                  '"ELEMENT","STATE",')
            + _line('1,12,14,2026,10,0,5,490,"EVENTO","IN101 - 1",'))
    (d,) = _served(body).payload(0)["records"]
    assert (d["time"], d["element"]) == ("10:00:05.490", "EVENTO")


# -- reading until the anchor --------------------------------------------------

def test_with_nothing_held_the_whole_file_is_read():
    relay = FakeRelay(range(1000, 0, -1), chunk=11_800)
    log = _log(relay)
    log.refresh()
    p = log.payload(0)
    assert p["total"] == 1000
    assert p["records"][0]["element"] == "EVENTO 1000"       # newest first
    assert p["records"][-1]["element"] == "EVENTO 0001"
    assert relay.files_closed == 1 and relay.closes == 1


def test_a_refresh_with_nothing_new_stops_in_the_first_chunk():
    relay = FakeRelay(range(1000, 0, -1), chunk=11_800)
    log = _log(relay)
    log.refresh()
    relay.reads = 0
    _refresh(log)
    assert relay.reads == 1
    assert log.payload(1000)["records"] == []
    assert log.payload(0)["read"]["new"] == 0


def test_a_burst_bigger_than_a_chunk_is_read_whole():
    """What the user asked about: a fault writes hundreds of records between
    two refreshes. Reading a fixed first chunk (~180 records on the 411L) would
    drop the oldest of them; the reader goes on until it meets the record it
    already had."""
    relay = FakeRelay(range(1000, 0, -1), chunk=11_800)
    log = _log(relay)
    log.refresh()
    relay.record(*range(1001, 1601))           # 600 new events at once
    relay.reads = 0
    _refresh(log)
    new = log.payload(1000)["records"]
    assert [r["element"] for r in new] == [f"EVENTO {n:04d}" for n in range(1600, 1000, -1)]
    assert not any(r["gap"] for r in new)
    assert relay.reads < 8                     # stopped at the anchor, not at the end


def test_the_numbering_continues_in_the_order_things_happened():
    relay = FakeRelay(range(10, 0, -1))
    log = _log(relay)
    log.refresh()
    relay.record(11, 12)
    _refresh(log)
    seqs = {r["element"]: r["seq"] for r in log.payload(0)["records"]}
    assert seqs["EVENTO 0011"] == 11 and seqs["EVENTO 0012"] == 12


def test_a_relay_that_no_longer_has_the_anchor_marks_a_gap():
    """More than the relay's buffer arrived (or the SER was cleared): the
    newest record held is gone from the file, so events between the two reads
    were lost on the relay itself -- and the screen has to say so."""
    relay = FakeRelay(range(1000, 0, -1))
    log = _log(relay)
    log.refresh()
    relay.record(*range(1001, 2201))           # 1200 > the 1000 the relay keeps
    _refresh(log)
    new = log.payload(1000)["records"]
    assert len(new) == 1000
    gaps = [r["element"] for r in new if r["gap"]]
    assert gaps == ["EVENTO 1201"]             # the oldest of the batch
    assert log.payload(0)["read"]["gap"] is True


def test_a_cleared_ser_does_not_repeat_what_was_already_shown():
    relay = FakeRelay(range(5, 0, -1))
    log = _log(relay)
    log.refresh()
    relay.events = [6, 3, 2, 1]                # 4 and 5 gone, 6 arrived
    _refresh(log)
    new = log.payload(5)["records"]
    assert [r["element"] for r in new] == ["EVENTO 0006"]
    assert new[0]["gap"] is True
    assert log.payload(0)["total"] == 6


def test_two_panels_asking_at_once_share_one_read():
    relay = FakeRelay(range(3, 0, -1))
    log = _log(relay)
    log.refresh()
    log.refresh()
    assert relay.connects == 1


def test_a_client_ahead_of_the_log_gets_everything_and_a_reset():
    relay = FakeRelay(range(3, 0, -1))
    log = _log(relay)
    log.refresh()
    p = log.payload(50)                        # the process restarted under it
    assert p["reset"] is True and len(p["records"]) == 3


def test_the_log_keeps_at_most_max_records(monkeypatch):
    monkeypatch.setattr(S, "MAX_RECORDS", 10)
    relay = FakeRelay(range(30, 0, -1))
    log = _log(relay)
    log.refresh()
    p = log.payload(0)
    assert p["total"] == 10
    assert p["records"][-1]["element"] == "EVENTO 0021"


# -- the other families ----------------------------------------------------------
#
# Headers and rows as each relay was measured to send them, over MMS, with the
# identification and the points renamed.

def _cser_2440(ns):
    """LF endings, OLDEST first, a serial number where the 411L has its RID."""
    out = _line('"SERIAL NO","FID","CID",', b"\n")
    out += _line('"1200000000","SEL-2440-R301-V1-Z009004-D20250414","1B0C",', b"\n")
    out += _line('"REC_NUM","YEAR","MONTH","DAY","HOUR","MIN","SEC","MSEC","USEC",'
                 '"ELEMENT","STATE",', b"\n")
    for i, n in reversed(list(enumerate(ns, 1))):
        mo, d, y, h, mi, s, ms, us, el, st = _event(n)
        out += _line(f'{i},{y},{mo},{d},{h},{mi},{s},{ms},{us},"{el}","{st}",', b"\n")
    return out


def _cser_2414(rows):
    """No USEC, and MSEC counts TENTHS of a millisecond."""
    out = _line('"SERIAL NO","FID","CID",', b"\n")
    out += _line('"1200000001","FID=SEL-2414-R502-V1-Z101200-D20260325","892A",', b"\n")
    out += _line('"REC_NUM","YEAR","MONTH","DAY","HOUR","MIN","SEC","MSEC",'
                 '"ELEMENT","STATE",', b"\n")
    for i, row in zip(range(len(rows), 0, -1), rows, strict=True):
        out += _line(f"{i},{row},", b"\n")
    return out


def _cser_751(rows):
    """One DATE and one TIME as text, in the order the DATE_F setting says."""
    out = _line('"SERIAL NO","FID","CID",')
    out += _line('"1200000002","FID=SEL-751-R500-V0-Z103101-D20260327","DED5",')
    out += _line('"REC_NUM","DATE","TIME","ELEMENT","STATE",')
    for i, row in zip(range(len(rows), 0, -1), rows, strict=True):
        out += _line(f"{i},{row},")
    return out


def _ser_txt(rows, clock="12/15/26"):
    """The 311C's `SER` report: the only SER file it serves."""
    out = (f"\r\nRELE2                             Date: {clock}    Time: 08:43:07.999\r\n"
           "SE TESTE\r\n\r\n"
           "FID=SEL-311C-1-R509-V0-Z104101-D20240709       CID=6562\r\n\r\n"
           "#     Date      Time           Element            State\r\n\r\n")
    for i, row in zip(range(len(rows), 0, -1), rows, strict=True):
        out += f"{i:<6d}{row}\r\n"
    return out.encode("latin-1")


def test_an_oldest_first_file_reads_in_the_same_order_as_a_newest_first_one():
    """The 2440, 2414, 751 and 311C write record 1 LAST. Read as the 411L's
    file is, the newest event would show at the bottom, and the first record
    of the file would be taken for what is new."""
    relay = FakeRelay(range(20, 0, -1), files={S.CSER_PATH: _cser_2440})
    log = _log(relay)
    log.refresh()
    p = log.payload(0)
    assert p["total"] == 20 and p["read"]["bad_lines"] == 0
    assert p["records"][0]["element"] == "EVENTO 0020"
    assert p["records"][0]["time"] == "10:00:20.4906"


def test_an_oldest_first_burst_is_read_whole_and_only_once():
    relay = FakeRelay(range(500, 0, -1), files={S.CSER_PATH: _cser_2440})
    log = _log(relay)
    log.refresh()
    relay.record(*range(501, 801))
    _refresh(log)
    new = log.payload(500)["records"]
    assert [r["element"] for r in new] == [f"EVENTO {n:04d}" for n in range(800, 500, -1)]
    assert not any(r["gap"] for r in new)
    _refresh(log)
    assert log.payload(800)["records"] == []


def test_the_2414_counts_tenths_of_a_millisecond():
    """`MSEC` 2012 is .2012 and 21 is .0021 in the relay's own SER report."""
    log = _served(_cser_2414(['2026,12,14,8,38,52,2012,"OUT103","Deasserted"',
                              '2026,12,14,8,39,8,21,"SV38T","Deasserted"']))
    assert [r["time"] for r in log.payload(0)["records"]] == [
        "08:39:08.0021", "08:38:52.2012"]


def test_the_2414_counts_tenths_even_when_no_value_gives_it_away():
    """One record just after the SER was cleared: 21 alone could be 21 ms."""
    log = _served(_cser_2414(['2026,12,14,8,39,8,21,"SV38T","Deasserted"']))
    assert log.payload(0)["records"][0]["time"] == "08:39:08.0021"


def test_a_message_with_no_state_is_a_record_too():
    """The 751 leaves the STATE column out of a relay message altogether."""
    log = _served(_cser_751(['"15/10/2026","04:31:50.038","Relay Powered Up"',
                             '"15/10/2026","06:11:47.779","CHAVE ABERTA","IN101"']))
    p = log.payload(0)
    assert p["read"]["bad_lines"] == 0
    assert [(r["element"], r["state"]) for r in p["records"]] == [
        ("CHAVE ABERTA", "IN101"), ("Relay Powered Up", "")]
    assert p["records"][1]["date"] == "15/10/2026"


def test_a_relay_with_no_cser_is_read_from_its_ser_report():
    rows = ["12/11/26  14:14:46.372    SER archive cleared",
            "12/11/26  14:14:48.159   SOTFE              Deasserted",
            "12/15/26  08:42:55.993   52A                Asserted"]
    relay = FakeRelay([], files={S.SER_PATH: lambda _ns: _ser_txt(rows)})
    log = _log(relay)
    log.refresh()
    p = log.payload(0)
    assert log.error == ""
    assert [(r["date"], r["time"], r["element"], r["state"]) for r in p["records"]] == [
        ("15/12/2026", "08:42:55.993", "52A", "Asserted"),
        ("11/12/2026", "14:14:48.159", "SOTFE", "Deasserted"),
        ("11/12/2026", "14:14:46.372", "SER archive cleared", "")]
    # The next refresh goes straight to the file that was there.
    relay.opened.clear()
    _refresh(log)
    assert relay.opened == [S.SER_PATH]
    assert log.payload(3)["records"] == []


# -- which number is the month -------------------------------------------------

_TODAY = datetime.date(2026, 12, 5)


@pytest.mark.parametrize("texts, clock, order", [
    ({"05/12/2026", "15/10/2026"}, "", "DMY"),          # 15 is not a month
    ({"12/05/2026", "10/15/2026"}, "", "MDY"),
    ({"2026/12/05"}, "", "YMD"),
    ({"05/12/2026"}, "05/12/2026", "DMY"),              # the relay's clock: today
    ({"12/05/26"}, "12/05/26", "MDY"),
    ({"26/12/05"}, "26/12/05", "YMD"),
    ({"05/12/2026", "06/12/2026"}, "", None),           # nothing settles it
    ({"05/12/2026"}, "01/02/2020", None),               # a clock nobody set
])
def test_the_date_order_is_found_and_never_assumed(texts, clock, order):
    """It is a setting (DATE_F), not a property of the model: two 2440s of one
    station were measured printing it in opposite orders."""
    assert S.date_order(texts, clock, _TODAY) == order


def test_a_751_with_ambiguous_dates_is_settled_by_its_own_clock(monkeypatch):
    """Its CSER.TXT says nothing about today; the report's header does."""
    monkeypatch.setattr(S, "_today", lambda: _TODAY)
    data = _cser_751(['"05/12/2026","04:31:50.038","A","1"'])
    relay = FakeRelay([], files={
        S.CSER_PATH: lambda _ns: data,
        S.SER_PATH: lambda _ns: _ser_txt([], clock="05/12/2026")})
    log = _log(relay)
    log.refresh()
    p = log.payload(0)
    assert p["records"][0]["stamp"] == "2026-12-05 04:31:50.038"
    assert p["read"]["raw_dates"] is False


def test_a_date_nothing_settles_is_shown_as_the_relay_wrote_it():
    data = _cser_751(['"05/12/2026","04:31:50.038","A","1"'])
    p = _served(data).payload(0)
    assert p["records"][0]["date"] == "05/12/2026"
    assert p["records"][0]["stamp"] == "05/12/2026 04:31:50.038"
    assert p["read"]["raw_dates"] is True


# -- failures ------------------------------------------------------------------

def test_a_file_nobody_recognises_is_an_error_and_not_an_empty_ser():
    """What the 2440, the 2414 and the 751 showed before their layouts were
    known: "0 registros", on a relay holding hundreds."""
    log = _served(_line('"REC","WHEN","WHAT",') + _line('1,"x","y",'))
    assert "formato" in log.error
    assert log.payload(0)["read"] == {}


def test_a_cleared_ser_is_empty_and_not_an_error():
    log = _served(cser([]))
    assert log.error == "" and log.payload(0)["total"] == 0


def test_a_relay_with_its_file_services_off_says_which_setting():
    """18 relays with EMMSFS = N: MMS answers, and every file request, the root
    directory included, comes back `file-non-existent`."""
    relay = FakeRelay([], files={})
    relay.missing = "file/file-non-existent (invoke 1)"
    relay.serves_files = False
    log = _log(relay)
    log.refresh()
    assert "EMMSFS" in log.error
    relay.serves_files = True
    log.refresh()
    assert "EMMSFS" not in log.error and "não tem" in log.error


@pytest.mark.parametrize("exc, words", [
    (MmsError("file/file-access-denied (invoke 3)"), "serviços de arquivo MMS"),
    (TransportError("expected CC(0xd0), got 0x80"), "recusou a conexão MMS"),
    (TransportError("cannot connect to 192.0.2.10:102: timed out"),
     "sem conexão MMS com 192.0.2.10:102 (timed out)"),
])
def test_a_failure_is_said_in_words_and_keeps_what_was_read(exc, words):
    relay = FakeRelay(range(3, 0, -1))
    log = _log(relay)
    log.refresh()
    relay.fail = exc
    _refresh(log)
    assert words in log.error
    assert log.payload(0)["total"] == 3
    assert relay.closes == 2                   # the association is let go anyway


def test_a_failed_read_does_not_hold_off_the_next_one():
    relay = FakeRelay(range(3, 0, -1))
    relay.fail = TransportError("cannot connect to 192.0.2.10:102: timed out")
    log = _log(relay)
    log.refresh()
    relay.fail = None
    log.refresh()                              # no wait: nothing was read
    assert log.error == "" and log.payload(0)["total"] == 3


# -- the route -----------------------------------------------------------------

def _harness(tmp_path, relay, ip="192.0.2.10", **defaults):
    """A GLV with one telnet diagram, `d1`, disconnected, whose SER comes from
    `relay`. Returns the registry too, so a test can age its last read."""
    registry = S.SerRegistry(_LOG, make_client=relay.client)
    h = build(build_glv_handler, tmp_path, GlvDefaults(**defaults),
              ser_registry=registry)
    d = GlvDiagram("d1", relay_name="RELE1", gle_name="GL1", gle_path=None,
                   ip=ip, port=23, relay_model=None, logger=_LOG,
                   scan_mode=SCAN_TELNET)
    st = h.sessions.state(h.session, "glv", h.handler.state_factory)
    st.diagrams["d1"] = d
    st.order.append("d1")
    st.active = "d1"
    return h, d, registry


def test_the_route_reads_the_relay_over_its_own_mms_connection(tmp_path):
    """A telnet diagram, disconnected: the SER still comes, from port 102 of
    the diagram's IP, and the diagram's link is never created."""
    relay = FakeRelay(range(3, 0, -1))
    h, d, _reg = _harness(tmp_path, relay)
    r = h.post("/ser?d=d1&after=0")
    assert r.status == 200
    body = r.json()
    assert body["relay"] == "RELE1" and body["last_seq"] == 3
    assert [x["element"] for x in body["records"]] == [
        "EVENTO 0003", "EVENTO 0002", "EVENTO 0001"]
    assert relay.addr == ("192.0.2.10", 102)
    assert d.link is None


def test_the_route_answers_only_what_came_after(tmp_path):
    relay = FakeRelay(range(3, 0, -1))
    h, _d, reg = _harness(tmp_path, relay)
    h.post("/ser?d=d1&after=0")
    relay.record(4)
    reg.log_for("192.0.2.10")._last_ok = None      # past MIN_REREAD_S
    r = h.post("/ser?d=d1&after=3")
    assert [x["element"] for x in r.json()["records"]] == ["EVENTO 0004"]


def test_a_relay_that_fails_is_a_502_with_the_reason(tmp_path):
    relay = FakeRelay([])
    relay.fail = MmsError("file/file-access-denied (invoke 3)")
    h, _d, _reg = _harness(tmp_path, relay)
    r = h.post("/ser?d=d1&after=0")
    assert r.status == 502
    assert "serviços de arquivo MMS" in r.json()["error"]


def test_the_route_refuses_what_it_cannot_do(tmp_path):
    relay = FakeRelay(range(3, 0, -1))
    h, _d, _reg = _harness(tmp_path, relay)
    assert h.post("/ser?d=d1&after=x").status == 400
    assert h.post("/ser?d=nope&after=0").status == 404
    h2, _d2, _r2 = _harness(tmp_path / "a", relay, ip="")
    assert h2.post("/ser?d=d1&after=0").status == 409
    h3, _d3, _r3 = _harness(tmp_path / "b", relay, no_relay=True)
    assert h3.post("/ser?d=d1&after=0").status == 409
    assert relay.connects == 0
