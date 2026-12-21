from dataclasses import dataclass


@dataclass(frozen=True)
class ReviewDescriptor:
    prefix: str
    marker_name: str

    @property
    def marker(self) -> str:
        return f'<meta name="{self.marker_name}" content="enabled" />'

    def declared_in(self, html: str) -> bool:
        return bool(self.marker_name) and self.marker in html


DELETION = ReviewDescriptor("/api/admin/connector-deletion-reviews", "umbod-connector-deletion-review-v1")
PERSONAL_OAUTH = ReviewDescriptor("/api/admin/connector-proposals", "umbod-personal-oauth-review-v2")
ACTION_REVIEW = ReviewDescriptor("/api/admin/action-reviews", "umbod-action-review-v2")
SUPPORTED_REVIEWS = (DELETION, PERSONAL_OAUTH, ACTION_REVIEW)
