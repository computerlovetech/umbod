---
type: Software Module
title: Administrator MCP boundary
description: Shared administrator tool composition and the dedicated administrator HTTP application.
---

# Files

- [config.py](./config.py) — Administrator listener settings and reserved port validation.
- [application.py](./application.py) — Dedicated MCP and HTTP factories, including portable connector authoring registration and validator lifetime.
- [composition.py](./composition.py) — Shared administrator assembly for both hosting modes; offers shared-namespace operations only with the filesystem.
- [authorization.py](./authorization.py) — Membership-based tool visibility and invocation authorization.
- [Connector configuration](./connector_configuration/README.md) — Connector catalog adapter and rejection mapping.
- [principal.py](./principal.py) — Authenticated administrator principal capture.
- [operation_facade.py](./operation_facade.py) — Discovery, inspection and change dispatch, with entry points that exclude shared-namespace operations.
- [operation_inputs.py](./operation_inputs.py) — Typed administrator operation requests, with and without shared-namespace operations.
- [operation_results.py](./operation_results.py) — Operation-tagged MCP result payloads, with and without shared-namespace results.
- [operation_registration.py](./operation_registration.py) — Observed registration, authorization and operation guidance matching the offered operations.

# Related decisions

- [ADR-015: Self-describing built-in MCP tool contracts](../../../../../project/architecture-records/ADR-015-self-describing-built-in-mcp-tool-contracts.md) — Administrator tool input schemas and agent-visible descriptions.
