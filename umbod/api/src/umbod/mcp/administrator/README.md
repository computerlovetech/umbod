---
type: Software Module
title: Administrator MCP boundary
description: Shared administrator tool composition, authorization and operation contracts.
---

# Files

- [revisions.py](./revisions.py) — Author checks, safe revision comparisons, direct application and browser links pinned to the reviewed state.
- [composition.py](./composition.py) — Administrator tools, shared interaction service, request-scoped public MCP registry access and portable authoring.
- [authorization.py](./authorization.py) — Membership-based tool visibility and invocation authorization.
- [Connector configuration](./connector_configuration/README.md) — Connector catalog adapter and rejection mapping.
- [principal.py](./principal.py) — Authenticated administrator principal capture.
- [internal_exposure.py](./internal_exposure.py) — Administrator access and revision checks for filesystem and agent behaviour tool exposure.
- [personal_oauth.py](./personal_oauth.py) — Safe policy, setup evidence and next actions for personal OAuth inspection and checks.
- [personal_oauth_operations.py](./personal_oauth_operations.py) — Matches local OAuth readiness to the registered installation and policy revision, guards explicit checks and guides recovery.
- [personal_tools.py](./personal_tools.py) — Administrator review and revision-checked activation of discovered personal MCP contracts.
- [confirmation.py](./confirmation.py) — Caller-bound human approval and authorization recheck for direct administrator changes.
- [human_interaction.py](./human_interaction.py) — Shared group and connector deletion delivery, caller identity checks and native continuation recovery.
- [deletion_targets.py](./deletion_targets.py) — Exact group and connector requests, preparation, native bindings and prompts.
- [downstream.py](./downstream.py) — Anonymous endpoint checks, local authentication status and guarded shared capability discovery.
- [publication.py](./publication.py) — Publication readiness and native and downstream publication through the shared publishers.
- [portable.py](./portable.py) — Combines portable readiness and publication with shared capability inspection and atomic tool, connector description and exposure changes.
- [Operations](./operations/README.md) — Register typed handlers by domain, with agent guidance, interaction requirements and recovery instructions.
- [skill_sources.py](./skill_sources.py) — Verified source inventory, shared setup authorization, publication inspection and pending preview preparation.
- [registry.py](./registry.py) — Derives request and result schemas, dispatch and direct-only visibility from explicit operation registrations.
- [services.py](./services.py) — Injected application services shared by administrator handlers.
- [operation_facade.py](./operation_facade.py) — Principal capture, common failures and progress for the three administrator tools.
- [grants.py](./grants.py) — Registration-bound grant snapshots and changes using shared application services.
- [namespace_deletion.py](./namespace_deletion.py) — Empty namespace deletion with caller-bound approval and policy and root revision checks.
- [provider_group_mappings.py](./provider_group_mappings.py) — Administrator access, indexed mapping errors and caller-bound approval for deleting the reviewed override.
- [group_operations.py](./group_operations.py) — Group creation, metadata updates and group deletion rejection guidance.
- [operation_inputs.py](./operation_inputs.py) — Shared request base and personal tool and internal exposure inputs.
- [envelopes.py](./envelopes.py) — Shared result envelopes for administrator operations and connector setup.
- [operation_results.py](./operation_results.py) — Connector configuration and publication state shared by inspection and write results.
- [gateway.py](./gateway.py) — Independent administrator and portable authoring providers with caller-specific setup schemas and private invocation handling.
- [setup_app.py](./setup_app.py) — Client negotiation and access to the shared App for Portable setup, personal OAuth creation and policy replacement, and deletion.
- [review_delivery.py](./review_delivery.py) — Descriptor-bound App and browser eligibility and same-channel delivery for new and recovered reviews.
- [setup_actions.py](./setup_actions.py) — App-only portable settings review, approval and publication of the approved revision.
- [setup_tools.py](./setup_tools.py) — Merges creation, status and browser-reviewed configuration proposals into access-specific administrator schemas.
- [operation_registration.py](./operation_registration.py) — Observed registration, authorization and agent-visible operation guidance.

# Related decisions

- [ADR-021: Human interaction priority in Admin MCP](../../../../../project/architecture-records/ADR-021-human-interaction-priority-in-admin-mcp.md) — Eligibility and fallback rules for administrator interactions.
- [ADR-015: Self-describing built-in MCP tool contracts](../../../../../project/architecture-records/ADR-015-self-describing-built-in-mcp-tool-contracts.md) — Administrator tool input schemas and agent-visible descriptions.
