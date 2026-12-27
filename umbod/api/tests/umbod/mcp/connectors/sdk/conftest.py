from pathlib import Path

import pytest

from umbod.mcp.connectors.sdk import uploads


@pytest.fixture
def upload_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bundle = tmp_path / "connector-upload/index.html"
    bundle.parent.mkdir()
    bundle.write_text("<main>Select a file</main>", encoding="utf-8")
    monkeypatch.setattr(uploads, "UPLOAD_APP_BUNDLE", bundle)
    return bundle
