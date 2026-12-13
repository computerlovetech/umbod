---
type: Software Module
title: Administrator MCP boundary
description: Shared administrator tool composition and the dedicated administrator HTTP application.
---

# Files

- [config.py](./config.py) — Administrator listener settings and reserved port validation.
- [application.py](./application.py) — Dedicated MCP and HTTP factories.
- [composition.py](./composition.py) — Administrator tools, request-scoped public MCP registry access and portable authoring for both hosting modes.
- [authorization.py](./authorization.py) — Membership-based tool visibility and invocation authorization.
- [Connector configuration](./connector_configuration/README.md) — Connector catalog adapter and rejection mapping.
- [principal.py](./principal.py) — Authenticated administrator principal capture.
- [portable.py](./portable.py) — Authorizes managed portable inspection, explicit publication and independent tool activation through the same readiness and storage checks as Administration.
- [operation_facade.py](./operation_facade.py) — Discovery, inspection and change dispatch to administrator operations.
- [group_operations.py](./group_operations.py) — Group lifecycle and mandatory elicitation before revision-checked deletion.
- [operation_inputs.py](./operation_inputs.py) — Typed administrator operation requests.
- [operation_results.py](./operation_results.py) — Operation-tagged results, including connector-compatible and typed group grant inspection.
- [operation_registration.py](./operation_registration.py) — Observed registration, authorization and agent-visible operation guidance.

# Related decisions

- [ADR-015: Self-describing built-in MCP tool contracts](../../../../../project/architecture-records/ADR-015-self-describing-built-in-mcp-tool-contracts.md) — Administrator tool input schemas and agent-visible descriptions.
