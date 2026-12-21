from pathlib import Path

from umbod.standalone_assets import standalone_asset


_ENTRY = Path("connector-deletion-review/index.html")


def browser_html() -> str | None:
    return load_browser_html(Path(__file__).parent)


def load_browser_html(hosting: Path) -> str | None:
    asset = standalone_asset(hosting / "frontend_assets" / _ENTRY)
    try:
        return asset.read_text(encoding="utf-8").strip() or None
    except (OSError, UnicodeDecodeError):
        return None
