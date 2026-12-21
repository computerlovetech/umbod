from umbod.review_descriptors import DELETION, PERSONAL_OAUTH, ReviewDescriptor
from umbod.rest.authentication.authorization import JwtClaims, JwtVerificationError


def browser_html(descriptor: ReviewDescriptor) -> str:
    return {DELETION: "<html>Review</html>", PERSONAL_OAUTH: "<html>Personal review</html>"}[descriptor]


class WorkspaceVerifier:
    def verify(self, token: str) -> JwtClaims:
        if token not in {"reviewer", "revoked", "machine@clients", "anonymous"}:
            raise JwtVerificationError("Invalid session")
        return JwtClaims(claims={
            "iss": "https://identity.example/", "sub": "" if token == "anonymous" else token,
            "groups": [] if token == "revoked" else ["umbod-admins"],
        })
