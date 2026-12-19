---
type: Software Module
title: Administrator MCP boundary
description: Shared administrator tool composition, authorization and operation contracts.
---

# Files

- [composition.py](./composition.py) — Administrator tools, request-scoped public MCP registry access and portable authoring for both hosting modes.
- [authorization.py](./authorization.py) — Membership-based tool visibility and invocation authorization.
- [Connector configuration](./connector_configuration/README.md) — Connector catalog adapter and rejection mapping.
- [principal.py](./principal.py) — Authenticated administrator principal capture.
- [internal_exposure.py](./internal_exposure.py) — Administrator access and revision checks for filesystem and agent behaviour tool exposure.
- [personal_tools.py](./personal_tools.py) — Administrator review and revision-checked activation of discovered personal MCP contracts.
- [confirmation.py](./confirmation.py) — Caller-bound human approval and authorization recheck for direct administrator changes.
- [publication.py](./publication.py) — Publication readiness, confirmation prompts and native and downstream publication through the shared publishers.
- [portable.py](./portable.py) — Authorizes managed portable inspection, explicit publication and independent tool activation through the same readiness and storage checks as Administration.
- [operation_facade.py](./operation_facade.py) — Discovery, inspection and change dispatch to administrator operations.
- [group_operations.py](./group_operations.py) — Group lifecycle and mandatory elicitation before revision-checked deletion.
- [operation_inputs.py](./operation_inputs.py) — Typed administrator operation requests.
- [operation_results.py](./operation_results.py) — Operation-tagged results, including connector-compatible and typed group grant inspection.
- [gateway.py](./gateway.py) — Independent administrator and portable authoring providers with caller-specific setup schemas and private invocation handling.
- [setup_app.py](./setup_app.py) — MCP Apps client negotiation and access to the bundled connector setup resource.
- [setup_actions.py](./setup_actions.py) — App-only portable settings review, approval and publication of the approved revision.
- [setup_tools.py](./setup_tools.py) — Connector setup routing and access-specific schemas for administrator inspection and changes.
- [operation_registration.py](./operation_registration.py) — Observed registration, authorization and agent-visible operation guidance.

# Related decisions

- [ADR-015: Self-describing built-in MCP tool contracts](../../../../../project/architecture-records/ADR-015-self-describing-built-in-mcp-tool-contracts.md) — Administrator tool input schemas and agent-visible descriptions.
