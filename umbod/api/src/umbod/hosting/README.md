---
type: Software Module
title: "Backend hosting"
description: "Supported composition boundary for REST, MCP, telemetry services and explicit ASGI embedding."
---

# Composition and embedding

- [__init__.py](./__init__.py) — Deferred package exports preserving original owner identities.
- [applications.py](./applications.py) — Builds REST and MCP applications for embedding.
- [contracts.py](./contracts.py) — Supported configuration, authentication and integration types for hosts.
- [config.py](./config.py) — Standalone and cluster deployment modes, process settings and advertised endpoint validation.

# ASGI service entrypoints

- [rest_service.py](./rest_service.py) — REST service application factory.
- [mcp_service.py](./mcp_service.py) — Single-listener MCP ASGI entrypoint for shared hosting.
- [telemetry_service.py](./telemetry_service.py) — Independent telemetry service entrypoint without REST startup dependencies.

# Hosting internals

- [Servers](./servers/README.md) — REST and collector hosting, public MCP and administrator listener composition.
- [Transport](./transport/README.md) — Shared listener supervision, TCP binding and shutdown deadlines.
- [Local mode](./local/README.md) — Local identity, browser access and loopback port selection.
- [Logging](./logging/README.md) — Outbound HTTP and MCP SDK logger setup and adapter registration.

# Browser assets

- [_frontend_build_hook.py](./_frontend_build_hook.py) — Packages the full workspace or just the standalone connector setup, upload and deletion review interfaces in a wheel.
- [frontend.py](./frontend.py) — Serves the bundled workspace and public browser configuration beside REST in local and configured modes.
- [review_host.py](./review_host.py) — Loads the standalone browser bundle and verifies support for the requested review.

# Related links

- [ADR-004](../../../../project/architecture-records/ADR-004-single-backend-api-and-desktop-boundary.md) — Backend-owned composition and host boundary; the retired Desktop product is not a supported host.
