---
type: Software Module
title: Backend source
description: API, MCP, CLI, and shared application services.
---

# Files

- [REST](umbod/rest/README.md) — HTTP endpoints, including authenticated filesystem browsing and breadcrumbs.
- [MCP](umbod/mcp/README.md) — Tool server.
- [CLI](umbod/cli/README.md) — Commands.
- [Core](umbod/core/README.md) — Application logic.
- [Configuration](umbod/config/README.md) — Runtime settings.
- [Model helpers](umbod/proxies.py) — Shared Pydantic types and field lookup for mappings and models.
- [Build identity](umbod/build_identity.py) — Immutable release and revision stamped during image builds, with explicit source-development defaults.
- [HTTP metadata](umbod/http_metadata.py) — Streaming-safe release headers and request-local correlation across REST and MCP.
- [Tracing](umbod/tracing.py) — W3C trace context, lifetime-bounded operation spans and optional batched OTLP export.
- [Installed connector startup](umbod/installed_startup.py) — Composes optional REST and MCP delivery reconciliation with offline validation and safe outcome logging.
- [SDK administrator runtime](umbod/sdk_runtime.py) — Shared HTTP credential store construction and lazy preparation and validation pools scoped to a REST lifespan or administrator MCP operation.
- [Async lifecycle](umbod/async_lifecycle.py) — Cleanup completion under repeated task and AnyIO cancellation.
- [Shared logging](umbod/logging.py) — Failure signal composition, logging receivers, and bounded JSON output.
- [Log adapters](umbod/log_adapters.py) — Per-logger translation of dependency messages into structured events or protected omissions.
- [Review descriptors](umbod/review_descriptors.py) — Shared administrator review URL prefixes and feature markers for REST, MCP and hosting.
- [Standalone assets](umbod/standalone_assets.py) — Resolves packaged review pages before source-checkout builds for browser and MCP App delivery.
- [Hosting](umbod/hosting/README.md) — Service startup.
- [Infrastructure](umbod/infrastructure/README.md) — External adapters.
- [Messaging](messaging/README.md) — Events.
