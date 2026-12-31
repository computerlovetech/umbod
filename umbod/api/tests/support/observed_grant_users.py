from datetime import UTC, datetime

from umbod.core.identity_directory import IdentityObservation
from umbod.core.identity_directory.store import DatabaseIdentityDirectory, read_observed_user
from umbod.core.persistence import Database


async def observe_grant_user(
    database: Database, issuer: str, subject: str, name: str,
) -> str:
    await DatabaseIdentityDirectory(database).observe(IdentityObservation(
        issuer=issuer, subject=subject, claim="groups", groups=("historical",),
        name=name, email="profile@example.org", email_verification="unknown",
        observed_at=datetime.now(UTC),
    ))
    async with database.read_session() as session:
        user = await read_observed_user(session, issuer, subject)
    assert user is not None
    return user.user_id
