from pathlib import Path

from umbod.hosting.deletion_review import load_browser_html


def test_browser_html_prefers_packaged_shell_and_only_uses_source_build_in_checkout(tmp_path: Path) -> None:
    api = tmp_path / "api"
    hosting = api / "src/umbod/hosting"
    bundle = hosting / "frontend_assets/connector-deletion-review/index.html"
    local = tmp_path / "frontend/build/connector-deletion-review/index.html"
    local.parent.mkdir(parents=True)
    local.write_text("development", encoding="utf-8")
    bundle.parent.mkdir(parents=True)
    assert load_browser_html(hosting) is None
    (api / "pyproject.toml").touch()
    assert load_browser_html(hosting) == "development"
    bundle.write_text("packaged", encoding="utf-8")
    assert load_browser_html(hosting) == "packaged"
    bundle.write_bytes(b"\xff")
    assert load_browser_html(hosting) is None
    bundle.write_text(" ", encoding="utf-8")
    assert load_browser_html(hosting) is None
