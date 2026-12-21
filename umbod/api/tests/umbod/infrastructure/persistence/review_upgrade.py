from pathlib import Path
from uuid import UUID, uuid4

from umbod.core.administrator.deletion_reviews import DeletionReviews, Review, ReviewActor
from umbod.core.persistence import Database


V6_REVIEWS = (Path(__file__).parent / "fixtures/v6/reviews.sql").read_text()


async def assert_reviews_preserved(database: Database) -> None:
    reviews = DeletionReviews(database, lambda: 1893455999, uuid4)
    actor = ReviewActor(subject="admin", issuer="https://identity.test")
    native = await reviews.native("native", actor, "client")
    assert native and native.review.status == "pending"
    claimed = await reviews.native("claimed", actor, "client")
    assert claimed and claimed.review.status == "indeterminate"
    gui = await reviews.inspect(UUID("cafecafe-0000-4000-8000-000000000001"))
    assert isinstance(gui, Review) and gui.status == "pending" and gui.mechanism == "browser_review"
    completed = await reviews.inspect(UUID("fefefefe-0000-4000-8000-000000000002"))
    assert isinstance(completed, Review) and completed.status == "completed"
    assert completed.receipt and completed.receipt.connector.connector_id == "connector-completed"
