import pytest
from pydantic import ValidationError

from umbod.core.messaging import RecipientEventRead, UserAudience


@pytest.mark.parametrize(("issuer", "subject"), [(" ", "valid"), ("valid", "\t")])
def test_user_audience_rejects_blank_identity(issuer: str, subject: str) -> None:
    with pytest.raises(ValidationError, match="must not be blank"):
        UserAudience(issuer=issuer, subject=subject)


@pytest.mark.parametrize(
    ("after_sequence", "limit"),
    [(-1, 1), (0, -1), (True, 1), (0, True), (2**63, 1), (0, 2**63)],
)
def test_recipient_read_rejects_invalid_pagination(
    after_sequence: int, limit: int
) -> None:
    with pytest.raises(ValidationError):
        RecipientEventRead(
            audience=UserAudience(issuer="issuer", subject="subject"),
            after_sequence=after_sequence,
            limit=limit,
        )


def test_recipient_read_requires_explicit_audience() -> None:
    with pytest.raises(ValidationError, match="audience"):
        RecipientEventRead.model_validate({"after_sequence": 0, "limit": 1})
