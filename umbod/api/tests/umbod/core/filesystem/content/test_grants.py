import base64
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from umbod.core.filesystem.content.grants import DownloadGrants, InvalidDownloadGrant, VerifiedDownload
from tests.umbod.core.filesystem.test_verified_identity import snapshot

_NOW = datetime(2026, 1, 1, 0, 0, 0, 123456, tzinfo=UTC)
_NODE = uuid4()
_CALLER = snapshot("confidential-subject", "private-issuer", ("sensitive-group",))


def _grants(at: datetime = _NOW) -> DownloadGrants:
    return DownloadGrants("shared-key", clock=lambda: at)


def test_opaque_grant_round_trips_across_workers_until_exact_expiry() -> None:
    issued = _grants().issue(_CALLER, _NODE, 7)
    assert issued.expires_at == _NOW + timedelta(seconds=300)
    expected = VerifiedDownload(snapshot=_CALLER, revision=7)
    assert _grants().verify(issued.token, _NODE) == expected
    assert _grants(issued.expires_at - timedelta(microseconds=1)).verify(issued.token, _NODE) == expected
    assert issued.token != _grants().issue(_CALLER, _NODE, 7).token
    raw = base64.urlsafe_b64decode(issued.token + "==")
    assert b"confidential-subject" not in raw
    assert b"sensitive-group" not in raw
    assert b"private-issuer" not in raw
    assert issued.token not in repr(issued)
    assert "confidential-subject" not in repr(expected)


@pytest.mark.parametrize("offset", [timedelta(microseconds=-1), timedelta(seconds=300), timedelta(seconds=301)])
def test_grant_rejected_outside_issuance_window(offset: timedelta) -> None:
    issued = _grants().issue(_CALLER, _NODE, 7)
    with pytest.raises(InvalidDownloadGrant):
        _grants(_NOW + offset).verify(issued.token, _NODE)


def test_grant_is_bound_to_node_and_key() -> None:
    issued = _grants().issue(_CALLER, _NODE, 7)
    with pytest.raises(InvalidDownloadGrant):
        _grants().verify(issued.token, uuid4())
    with pytest.raises(InvalidDownloadGrant):
        DownloadGrants("other-key", clock=lambda: _NOW).verify(issued.token, _NODE)


@pytest.mark.parametrize("malformed", ["", "A", "é", "AA", "!", "="])
def test_malformed_grant_rejected_without_reflecting_input(malformed: str) -> None:
    with pytest.raises(InvalidDownloadGrant) as error:
        _grants().verify(malformed, _NODE)
    assert not str(error.value)


def test_modified_or_noncanonical_grant_rejected() -> None:
    token = _grants().issue(_CALLER, _NODE, 7).token
    modified = ("B" if token.startswith("A") else "A") + token[1:]
    with pytest.raises(InvalidDownloadGrant):
        _grants().verify(modified, _NODE)
    with pytest.raises(InvalidDownloadGrant):
        _grants().verify(token + "=", _NODE)


def test_blank_key_rejected() -> None:
    with pytest.raises(ValueError, match="Missing download key"):
        DownloadGrants.production(" ")
