---
type: Software Module
title: "MCP boundary"
description: "MCP application composition, capability exposure, authentication and protocol observability."
---

# Files

- [config.py](./config.py) — MCP runtime and discovery settings.
- [auth_settings.py](./auth_settings.py) — OIDC and OAuth client storage settings.
- [filesystem_settings.py](./filesystem_settings.py) — MCP file size limits, content backend selection, and approval settings.
- [__init__.py](./__init__.py) — Package exports.
- [administrator/](./administrator/README.md) — Administrator tool composition, discovery and access policies.
- [agent_instructions.py](./agent_instructions.py) — Agent setup guidance resource.
- [agent_behaviour/](./agent_behaviour/README.md) — Authenticated current playbooks, user-requested diagnostics and durable self-report receipts.
- [assets/](./assets/) — MCP assets.
- [sdk_authoring.py](./sdk_authoring.py) — Administrator MCP resource index and linked references from the installed SDK.
- [SDK connector authoring guide](./assets/sdk-connector-authoring.md) — SDK workflow served as an administrator MCP resource.
- [auth/](./auth/README.md) — Provider composition, explicit transport authentication and caller capture.
- [authorization.py](./authorization.py) — FastMCP permission bridge.
- [connectors/](./connectors/README.md) — Connector-kind discovery, invocation, runtime and personal recovery adapters.
- [context.py](./context.py) — Application configuration and runtime dependencies.
- [elicitation/](./elicitation/README.md) — Shared human confirmation with modern continuations and legacy elicitation.
- [events/](./events/README.md) — Public MCP Events discovery, polling and signed webhooks for filesystem changes, private inboxes, channels and shared feeds.
- [filesystem/](./filesystem/README.md) — Personal/shared namespace browsing, content, updates, deletion and individual file/folder sharing.
- [skills/](./skills/README.md) — Publish authorized SkillSource snapshots through the standard MCP Skills extension.
- [listeners/](./listeners/README.md) — Invocation observation adapters.
- [live_permission_updates.py](./live_permission_updates.py) — Permission synchronization.
- [logging/](./logging/) — Invocation, audit and SDK logging.
- [logging/audit/discovery.py](./logging/audit/discovery.py) — Sanitized client initialization and discovery facts and their debugging receiver.
- [logging/auth.py](./logging/auth.py) — Maps FastMCP authentication templates to safe OAuth events without client, provider or credential text.
- [logging/disconnect.py](./logging/disconnect.py) — Observes interrupted MCP POST bodies and correlates warnings without exposing payloads or raw identifiers.
- [logging/protocol.py](./logging/protocol.py) — Sanitized protocol completions, including the original Events discovery marker.
- [logging/sdk.py](./logging/sdk.py) — Translates SDK transport and session records into structured events without exposing session IDs.
- [MCP ASGI entrypoint](../hosting/mcp_service.py) — Shared hosting via `umbod.hosting.mcp_service:app`.
- [messaging/](./messaging/README.md) — Event replay and runtime synchronization.
- [metrics/](./metrics/README.md) — Invocation and protocol metrics.
- [middleware/](./middleware/README.md) — Protocol middleware.
- [sdk_drafts.py](./sdk_drafts.py) — Administrator draft authoring, offline validation, and submission in shared and dedicated hosting modes.
- [sdk_draft_contracts.py](./sdk_draft_contracts.py) — Draft, discovery, and submission schemas, receipts, and model-readable validation reports.
- [sdk_draft_names.py](./sdk_draft_names.py) — Reserved names for SDK authoring.
- [connector_setup.py](./connector_setup.py) — Administrator setup operations, authoring visibility and browser or embedded review delivery.
- [connector_setup_base.py](./connector_setup_base.py) — Immutable contract base for setup and personal OAuth models that rejects extra fields and hides invalid input.
- [connector_setup_contracts.py](./connector_setup_contracts.py) — Typed operation requests and results with agent-facing recovery guidance.
- [connector_setup_inspection.py](./connector_setup_inspection.py) — Read-only setup requirements and safe metadata for downstream MCP and managed SDK connectors.
- [connector_setup_operations.py](./connector_setup_operations.py) — Binds personal OAuth creation and policy replacement to the caller and client and recovers the original review before channel selection.
- [sdk_targets.py](./sdk_targets.py) — Registers target-specific proposal, inspection, submission and revision mappings for Admin MCP.
- [sdk_http.py](./sdk_http.py) — HTTP proposal fields, non-secret target summaries and browser setup guidance.
- [sdk_setup_submission.py](./sdk_setup_submission.py) — Adds the active revision, declared target requirements and eligible target IDs to submission receipts.
- [proxies.py](./proxies.py) — Deferred runtime bindings.
- [http_transport.py](./http_transport.py) — HTTP body limits, session setup, authenticated Events discovery selection, aliases and routing header validation.
- [public_app.py](./public_app.py) — Public app assembly, administrator eligibility, persistent runtime readers, connector stores, OpenAI Events compatibility and original discovery registration.
- [responses/](./responses/README.md) — Built-in outcome metadata, safe argument issues, and explicit operation progress.
- [runtime_adapters.py](./runtime_adapters.py) — Explicit production construction for injected invocation adapters.
- [settings.py](./settings.py) — MCP settings.
- [signals/](./signals/README.md) — Neutral execution events.
- [telemetry/](./telemetry/README.md) — Required application telemetry and listener composition.
- [usage/](./usage/README.md) — Trusted personal usage completion collection and bounded asynchronous persistence.
- [Public tool composition](./public_tools.py) — Server-owned exposure setup and independent filesystem and diagnostics providers.
- [Tools](./tools/README.md) — Provider registration, direct visibility, shared discovery and execution.

# Architecture

- [ADR-008](../../../../project/architecture-records/ADR-008-event-synchronized-tool-runtime.md) — Event-synchronized discovery and operation-scoped invocation authority.
- [Hosting boundary](../hosting/README.md) — Supported embedding API.
