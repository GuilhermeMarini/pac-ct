"""A relay that serves files over MMS, as far as a client of `FileTransfer` can tell.

It answers the way the five models that serve their settings were seen to: a
listing of `/SETTINGS/` with full paths, `duplicate-filename` for a file or a
folder that is not there, and -- with the file services off -- `non-existent`
for everything, the root included. Whatever else a reading does to a relay
shows up in `opened`, and anything that is not one of the calls below raises,
which is how a test sees that nothing is ever written.
"""

from __future__ import annotations

from types import SimpleNamespace

from py61850.errors import MmsError, TransportError


def settings_file(section: str, *lines: str, model: str = "SEL-411L") -> bytes:
    return "\r\n".join(["[INFO]", f"RELAYTYPE={model}", f"[{section}]", *lines, ""]).encode()


class FakeFileRelay:
    def __init__(self, files: dict[str, bytes], *, chunk: int = 4096):
        self.files = dict(files)
        self.chunk = chunk
        self.listing: list[str] | None = None       # instead of the real paths
        self.refuses: set[str] = set()
        self.fails: dict[str, Exception] = {}        # path -> raised on open
        self.serves_files = True
        self.connect_error: Exception | None = None
        self.on_chunk = None                         # called with (path, bytes so far)
        self.asked: list[tuple[str, int]] = []
        self.opened: list[str] = []
        self.connects = self.closes = 0

    def client(self, ip: str, port: int) -> _Client:
        self.asked.append((ip, port))
        return _Client(self)


class _Client:
    def __init__(self, relay: FakeFileRelay):
        self.relay = relay

    def connect(self):
        self.relay.connects += 1
        if self.relay.connect_error is not None:
            raise self.relay.connect_error

    def close(self):
        self.relay.closes += 1

    def file_directory(self, path=None):
        if not self.relay.serves_files:
            raise MmsError("file/file-non-existent (invoke 3)")
        paths = self.relay.listing if self.relay.listing is not None else list(self.relay.files)
        if path is not None:
            paths = [p for p in paths if p.startswith(path)]
            if not paths:
                raise MmsError("file/duplicate-filename (invoke 3)")
        return [SimpleNamespace(name=p, size=len(self.relay.files.get(p, b"")) + 7)
                for p in paths]

    def get_file(self, name, progress=None):
        self.relay.opened.append(name)
        if name in self.relay.fails:
            raise self.relay.fails[name]
        if name in self.relay.refuses:
            raise MmsError("file/file-access-denied (invoke 5)")
        if not self.relay.serves_files:
            raise MmsError("file/file-non-existent (invoke 5)")
        if name not in self.relay.files:
            raise MmsError("file/duplicate-filename (invoke 5)")
        data = self.relay.files[name]
        if progress:
            progress(0, len(data) + 7)
        for end in range(self.relay.chunk, len(data) + self.relay.chunk, self.relay.chunk):
            if self.relay.on_chunk is not None:
                self.relay.on_chunk(name, min(end, len(data)))
            if progress:
                progress(min(end, len(data)), len(data) + 7)
        return data


CFG = b"[INFO]\r\nRELAYTYPE=SEL-411L\r\nFID=SEL-411L-R133\r\n[CLASSES]\r\n"


def relay_411l(rid: str = "LT1", **more: bytes) -> FakeFileRelay:
    """A 411L with three logic groups. `more` adds or replaces files by base
    name: `SET_O1=b"..."`."""
    files = {
        "/CFG.TXT": CFG,
        "/SETTINGS/SET_G1.TXT": settings_file("G1", f'"RID","{rid}"', '"NFREQ",60'),
        "/SETTINGS/SET_L1.TXT": settings_file("L1", '"PLT01S","TPA1"', '"PLT01R","NA"'),
        "/SETTINGS/SET_L2.TXT": settings_file("L2", '"PLT01S","TPB1"'),
        "/SETTINGS/SET_L3.TXT": settings_file("L3", '"PLT01S","TPC1"'),
        "/SETTINGS/SET_ALL.TXT": b"x" * 5000,
    }
    files.update({f"/SETTINGS/{base}.TXT": data for base, data in more.items()})
    return FakeFileRelay(files)


def no_answer(ip: str) -> TransportError:
    return TransportError(f"cannot connect to {ip}:102: timed out")
