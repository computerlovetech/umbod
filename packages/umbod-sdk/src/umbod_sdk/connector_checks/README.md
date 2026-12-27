---
type: Software Module
title: Connector metadata checks
description: Source project checks, SDK compatibility and published image metadata verification.
---

# Files

- [__init__.py](./__init__.py) — Public checking interface.
- [checker.py](./checker.py) — Static validation of project metadata, declared bundles and SDK requirements.
- [cli.py](./cli.py) — Connector check command.
- [compatibility.py](./compatibility.py) — Release identity and SDK label contracts.
- [models.py](./models.py) — Check requests and results.
- [port.py](./port.py) — Project read contract.
- [readers.py](./readers.py) — Reads descriptors and declared files without following links.
- [registry.py](./registry.py) — OCI release metadata.
- [registry_transport.py](./registry_transport.py) — Registry HTTP transport.

# Related links

- [ADR-003](../../../../../umbod/project/architecture-records/ADR-003-umbod-specific-connector-cli.md) — SDK connector CLI scope.
