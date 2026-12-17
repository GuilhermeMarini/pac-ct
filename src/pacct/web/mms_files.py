"""What the tools that read a relay's files over MMS have in common.

Two of them do: the GLV's SER panel (`web/glv/ser.py`) and the Comparador de
Ajustes (`web/settings_compare/online.py`). Both open a connection of their own
to port 102, only ever list and read, and meet the same refusals. What each one
says about a refusal is its own business -- the two screens are read by someone
trying to do different things -- so this module names the failure and stops
there.
"""

from __future__ import annotations

from py61850 import FileTransfer
from py61850.errors import MmsError, TransportError

MMS_PORT = 102
SOCKET_TIMEOUT = 10.0


def default_client(ip: str, port: int) -> FileTransfer:
    return FileTransfer(ip, port, timeout=SOCKET_TIMEOUT)


def is_missing(e: Exception) -> bool:
    """Whether the relay said the file is not there.

    py61850 0.5.0's `MmsError` carries no error class, so this reads the text.
    A missing file answers `duplicate-filename`; `non-existent` is what a relay
    with its file services off answers.
    """
    text = str(e)
    return "duplicate-filename" in text or "non-existent" in text


def services_off(client) -> bool:
    """Whether the relay serves no file at all: its root directory is as
    missing as the file just asked for (`EMMSFS = N`)."""
    try:
        client.file_directory(None)
    except MmsError as e:
        if is_missing(e):
            return True
        raise
    return False


def failure_kind(e: Exception) -> str:
    """`unreachable`, `refused`, `lost` or `other`."""
    text = str(e)
    if text.startswith("cannot connect"):
        return "unreachable"
    if "expected CC" in text:
        # A COTP disconnect where the confirm should be: something listens on
        # 102 and will not have us (measured on an RTAC).
        return "refused"
    if isinstance(e, (TransportError, OSError)):
        return "lost"
    return "other"
