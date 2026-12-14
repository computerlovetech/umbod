import json
import logging

import pytest

from umbod.hosting.mcp_logging import configure_mcp_logging
from umbod.logging import configure_server_logging


@pytest.mark.usefixtures("isolated_logging")
def test_warning_level_promotes_rejections_but_not_routine_session_events(
    capsys: pytest.CaptureFixture[str],
) -> None:
    manager = logging.getLogger("mcp.server.streamable_http_manager")
    configure_mcp_logging("test", "WARNING", configure_server_logging)
    manager.info("StreamableHTTP session manager started")
    manager.info("Rejected request with unknown or expired session ID: private-value")

    payload = json.loads(capsys.readouterr().out)
    assert payload["severity_text"] == "WARNING"
    assert payload["attributes"]["event.name"] == "mcp.session.rejected"

    configure_mcp_logging("test", "ERROR", configure_server_logging)
    assert not manager.isEnabledFor(logging.INFO)
