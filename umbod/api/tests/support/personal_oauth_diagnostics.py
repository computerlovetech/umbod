from umbod.core.connectors.downstream_mcp.personal.oauth.diagnostics import OAuthCleanupOperation
from umbod.core.connectors.downstream_mcp.personal.oauth.failures import OAuthFailureEvidence


class RecordingOAuthFailureObserver:
    def __init__(self) -> None:
        self.failures: list[tuple[str, OAuthFailureEvidence]] = []
        self.cleanup_failures: list[tuple[str, OAuthCleanupOperation]] = []

    def report_cleanup(self, connector_id: str, operation: OAuthCleanupOperation) -> None:
        self.cleanup_failures.append((connector_id, operation))

    def report(self, connector_id: str, evidence: OAuthFailureEvidence) -> None:
        self.failures.append((connector_id, evidence))
