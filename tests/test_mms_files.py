"""What every reader of a relay's files over MMS has to tell apart.

The GLV's SER panel and the Comparador de Ajustes read different files off the
same service, and a relay refuses both in the same few ways. The spellings here
are the ones relays were seen to answer with: a file that is not there is
`duplicate-filename`, and a relay with its file services off answers
`non-existent` to everything, the root directory included.
"""

from __future__ import annotations

import pytest
from py61850.errors import MmsError, TransportError

from pacct.web import mms_files as M


@pytest.mark.parametrize("error, kind", [
    (TransportError("cannot connect to 192.0.2.25:102: timed out"), "unreachable"),
    (TransportError("expected CC(0xd0), got 0x80"), "refused"),
    (TransportError("connection closed by peer"), "lost"),
    (OSError("[Errno 104] Connection reset by peer"), "lost"),
    (MmsError("file/file-access-denied (invoke 3)"), "other"),
])
def test_a_failure_is_one_of_four_kinds(error, kind):
    assert M.failure_kind(error) == kind


@pytest.mark.parametrize("text, missing", [
    ("file/duplicate-filename (invoke 1)", True),
    ("file/file-non-existent (invoke 1)", True),
    ("file/file-access-denied (invoke 1)", False),
])
def test_a_missing_file_is_told_from_a_refused_one(text, missing):
    assert M.is_missing(MmsError(text)) is missing


class _Root:
    def __init__(self, answer):
        self.answer = answer

    def file_directory(self, path=None):
        assert path is None
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_services_are_off_when_the_root_itself_is_missing():
    assert M.services_off(_Root(MmsError("file/file-non-existent (invoke 2)"))) is True


def test_services_are_on_when_the_root_answers():
    assert M.services_off(_Root([])) is False


def test_another_refusal_of_the_root_is_not_swallowed():
    with pytest.raises(MmsError):
        M.services_off(_Root(MmsError("service/3")))
