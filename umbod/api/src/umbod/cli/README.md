---
type: Software Module
title: "Command-line interface"
description: "Service startup, configuration inspection, connector validation and offline migration commands."
---

# Files

- [__init__.py](./__init__.py) — Package exports.
- [api.py](./api.py) — Starts the configured REST server with optional packaged workspace hosting.
- [cleanup.py](./cleanup.py) — Explicit one-shot retention jobs and shared persistence lifetime.
- [config.py](./config.py) — Configuration inspection commands.
- [connectors.py](./connectors.py) — Validates SDK projects or unpacked distributions offline against the target runtime.
- [local.py](./local.py) — Launches the standalone workspace and announces its resolved loopback URLs after startup.
- [local_boot.py](./local_boot.py) — Styles the Local mode terminal wordmark and ready endpoint summary.
- [main.py](./main.py) — Command registration.
- [mcp.py](./mcp.py) — MCP startup, effective listener-port validation and supervised hosting delegation.
- [migrate.py](./migrate.py) — Application database revision status, explicit application and offline local-to-S3 file migration.
- [telemetry.py](./telemetry.py) — Standalone Uvicorn telemetry receiver command.

# Related knowledge

- [Hosting boundary](../hosting/README.md) — Supported service composition.
- [ADR-003](../../../../project/architecture-records/ADR-003-umbod-specific-connector-cli.md) — Umbod-specific CLI ownership versus SDK authoring tools.
