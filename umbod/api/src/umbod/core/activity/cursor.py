from base64 import b64decode, b64encode
from hashlib import sha256

from pydantic import ValidationError

from umbod.core.telemetry.analytics.write_models import OwnedLog
from umbod.core.usage.models import UsageWindowDays

from .models import ActivityPeriod, InvalidSessionCursor, SessionCursor, SessionPosition


def _binding(owner: OwnedLog) -> str:
    return sha256(f'umbod.activity.cursor.v1:{owner.owner_id}'.encode()).hexdigest()


def encode_session_cursor(
    owner: OwnedLog, period: ActivityPeriod, search: str, position: SessionPosition,
) -> str:
    cursor = SessionCursor(
        version=1, owner_binding=_binding(owner), days=period.days, as_of=period.as_of, search=search, position=position,
    )
    return b64encode(cursor.model_dump_json().encode(), altchars=b'-_').decode('ascii')


def decode_session_cursor(
    token: str, owner: OwnedLog, days: UsageWindowDays, search: str,
) -> SessionCursor | InvalidSessionCursor:
    try:
        payload = b64decode(token, altchars=b'-_', validate=True)
    except ValueError:
        return InvalidSessionCursor()
    try:
        cursor = SessionCursor.model_validate_json(payload)
    except (ValidationError, OverflowError):
        return InvalidSessionCursor()
    if (cursor.owner_binding, cursor.days, cursor.search) != (_binding(owner), days, search):
        return InvalidSessionCursor()
    return cursor
