---
type: Software Module
title: "Backend hosting"
description: "Supported composition boundary for REST, MCP, telemetry services and explicit ASGI embedding."
---

# Files

- [config.py](./config.py) — Standalone and cluster deployment modes, process settings and advertised endpoint validation.
- [__init__.py](./__init__.py) — Deferred package exports preserving original owner identities.
- [api_server.py](./api_server.py) — Single-process REST and private collector hosting with shared analytics and development reload.
- [applications.py](./applications.py) — Application composition.
- [contracts.py](./contracts.py) — Supported hosting contracts.
- [_frontend_build_hook.py](./_frontend_build_hook.py) — Opt-in bundling of the static frontend when building a wheel.
- [deletion_review.py](./deletion_review.py) — Loads the packaged or locally built standalone connector deletion review shell.
- [frontend.py](./frontend.py) — Serves the bundled workspace and public Local mode configuration beside REST.
- [http_logging.py](./http_logging.py) — Configures outbound HTTP client logging for API, MCP and local servers.
- [listener_sockets.py](./listener_sockets.py) — TCP socket reservation and actionable bind errors.
- [listeners.py](./listeners.py) — Supervised HTTP listeners, parent-owned ASGI lifespans, readiness and shutdown.
- [local_browser.py](./local_browser.py) — Browser-origin checks for credential-free standalone REST.
- [local_runtime.py](./local_runtime.py) — Packaged Local mode identity, durable state, and coordination of loopback REST and MCP.
- [local_sockets.py](./local_sockets.py) — Reserves loopback sockets and applies fallback only to automatic ports.
- [administrator.py](./administrator.py) — Shared administrator dependencies, dedicated authentication, tool exposure projection and HTTP lifespan.
- [mcp_logging.py](./mcp_logging.py) — Configures MCP SDK logger levels and registers authentication, transport and session adapters at startup.
- [mcp_server.py](./mcp_server.py) — Supervised shared or separate administrator MCP listeners with shared persistence and development reload.
- [mcp_service.py](./mcp_service.py) — Single-listener MCP ASGI entrypoint for shared hosting.
- [rest_service.py](./rest_service.py) — REST service entrypoint.
- [shutdown.py](./shutdown.py) — Lightweight process shutdown deadline independent of application composition.
- [telemetry_service.py](./telemetry_service.py) — Independent telemetry service entrypoint without REST startup dependencies.

# Related links

- [ADR-004](../../../../project/architecture-records/ADR-004-single-backend-api-and-desktop-boundary.md) — Backend-owned composition and host boundary; the retired Desktop product is not a supported host.
