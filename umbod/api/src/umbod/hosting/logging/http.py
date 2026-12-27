from umbod.log_adapters import StructuredLogAdapter
from umbod.logging import configure_warning_promotion


def configure_http_log_adapters(level: str) -> dict[str, StructuredLogAdapter]:
    from umbod.infrastructure import create_http_log_adapters

    adapters = create_http_log_adapters()
    for name in adapters:
        configure_warning_promotion(name, level)
    return adapters
