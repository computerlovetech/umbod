from pathlib import Path

from umbod.review_descriptors import ReviewDescriptor
from umbod.standalone_assets import standalone_asset


_ENTRY = Path(__file__).parent / "frontend_assets/connector-deletion-review/index.html"


def browser_html(descriptor: ReviewDescriptor) -> str | None:
    try:
        html = standalone_asset(_ENTRY).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return html if descriptor.declared_in(html) else None
