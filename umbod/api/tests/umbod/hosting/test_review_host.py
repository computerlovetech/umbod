from pathlib import Path
from unittest.mock import Mock

import pytest

from umbod.hosting import review_host
from umbod.review_descriptors import ACTION_REVIEW, DELETION, PERSONAL_OAUTH
from umbod.standalone_assets import standalone_asset


def test_standalone_asset_prefers_packaged_shell_and_only_uses_source_build_in_checkout(tmp_path: Path) -> None:
    api = tmp_path / "api"
    bundle = api / "src/umbod/hosting/frontend_assets/connector-deletion-review/index.html"
    local = tmp_path / "frontend/build/connector-deletion-review/index.html"
    bundle.parent.mkdir(parents=True)
    local.parent.mkdir(parents=True)
    local.touch()
    assert standalone_asset(bundle) == bundle
    (api / "pyproject.toml").touch()
    assert standalone_asset(bundle) == local
    bundle.touch()
    assert standalone_asset(bundle) == bundle


def test_browser_requires_the_requested_review_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = tmp_path / "index.html"
    monkeypatch.setattr(review_host, "standalone_asset", Mock(return_value=bundle))
    assert review_host.browser_html(DELETION) is None
    oauth = '<meta name="umbod-personal-oauth-review-v2" content="enabled" />'
    bundle.write_text(oauth, encoding="utf-8")
    assert review_host.browser_html(PERSONAL_OAUTH) == oauth
    assert review_host.browser_html(DELETION) is None
    deletion = '<meta name="umbod-connector-deletion-review-v1" content="enabled" />'
    bundle.write_text(deletion, encoding="utf-8")
    assert review_host.browser_html(DELETION) == deletion
    assert review_host.browser_html(PERSONAL_OAUTH) is None
    bundle.write_text('<meta name="umbod-action-review-v1" content="enabled" />', encoding="utf-8")
    assert review_host.browser_html(ACTION_REVIEW) is None
    action = '<meta name="umbod-action-review-v2" content="enabled" />'
    bundle.write_text(action, encoding="utf-8")
    assert review_host.browser_html(ACTION_REVIEW) == action
    bundle.write_bytes(b"\xff")
    assert review_host.browser_html(DELETION) is None
    bundle.write_text('<meta name="umbod-personal-oauth-review-v20" content="enabled" />', encoding="utf-8")
    assert review_host.browser_html(DELETION) is None
    assert review_host.browser_html(PERSONAL_OAUTH) is None
