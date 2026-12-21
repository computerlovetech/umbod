from pathlib import Path

import pytest

from umbod.review_descriptors import DELETION, PERSONAL_OAUTH
from umbod.mcp.administrator import setup_app


_PIN = "__UMBOD_ADMIN_REVIEW_ORIGIN__"


@pytest.mark.parametrize(("layout", "available"), [("site-packages", False), ("src", True)])
def test_deletion_app_uses_local_build_only_in_source_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout: str, available: bool,
) -> None:
    api = tmp_path / "api"
    packaged = api / layout / "umbod/hosting/frontend_assets/connector-setup/index.html"
    packaged.parent.mkdir(parents=True)
    monkeypatch.setattr(setup_app, "SETUP_APP_BUNDLE", packaged)
    local = tmp_path / "frontend/build/connector-setup/index.html"
    local.parent.mkdir(parents=True)
    local.write_text(_PIN + DELETION.marker, encoding="utf-8")
    assert not setup_app.review_app_available(DELETION)
    (api / "pyproject.toml").touch()
    assert setup_app.review_app_available(DELETION) is available
    packaged.write_text(_PIN * 2 + DELETION.marker, encoding="utf-8")
    assert not setup_app.review_app_available(DELETION)
    packaged.write_text(_PIN + DELETION.marker, encoding="utf-8")
    assert setup_app.review_app_available(DELETION)
    assert not setup_app.review_app_available(PERSONAL_OAUTH)
    packaged.write_text(_PIN + '<meta name="umbod-connector-deletion-review-v10" content="enabled" />', encoding="utf-8")
    assert not setup_app.review_app_available(DELETION)
