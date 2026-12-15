---
type: Software Module
title: "Administration"
description: "Administration contracts, browser clients and feature state for connector and permission management."
---

# Files

- [Log analytics](./analytics/README.md) — Instance-wide log-count query contracts and feature state.

- [capability-catalogs.ts](./capability-catalogs.ts) — Prompt and resource catalogue contracts.
- [capability-catalogs.spec.ts](./capability-catalogs.spec.ts) — Catalogue contract tests.
- [capability-contract.ts](./capability-contract.ts) — Selected capability sections, connector identities and permitted patch operations.
- [connector-capabilities-api.ts](./connector-capabilities-api.ts) — Shared connector capability reads and updates.
- [connector-capabilities-api.test.ts](./connector-capabilities-api.test.ts) — Selection, privacy, revision and operation contract tests.
- [capability-views.ts](./capability-views.ts) — Catalogue presentation and tool settings projections.
- [capability-descriptions.ts](./capability-descriptions.ts) — Capability description models.
- [capability-descriptions.spec.ts](./capability-descriptions.spec.ts) — Description contract tests.
- [clipboard.ts](./clipboard.ts) — Clipboard interaction.
- [connector-capabilities.ts](./connector-capabilities.ts) — Capability selection and URL helpers.
- [connector-capabilities.test.ts](./connector-capabilities.test.ts) — Capability navigation tests.
- [connector-details-browser-api.ts](./connector-details-browser-api.ts) — Native connector detail client.
- [connectors.ts](./connectors.ts) — Native connector and tool models.
- [connectors-api.ts](./connectors-api.ts) — Native connector HTTP adapter.
- [connectors-api.spec.ts](./connectors-api.spec.ts) — Native connector API tests.
- [connectors-forms.ts](./connectors-forms.ts) — Native connector form validation.
- [downstream-mcp-connectors.ts](./downstream-mcp-connectors.ts) — Shared and Personal MCP models.
- [downstream-mcp-connectors.spec.ts](./downstream-mcp-connectors.spec.ts) — MCP contract tests.
- [downstream-mcp-connectors-api.ts](./downstream-mcp-connectors-api.ts) — MCP administration HTTP adapter.
- [downstream-mcp-errors.ts](./downstream-mcp-errors.ts) — MCP failure presentation.
- [downstream-mcp-errors.spec.ts](./downstream-mcp-errors.spec.ts) — MCP failure tests.
- [group-permissions.ts](./group-permissions.ts) — Connector grant models.
- [group-permissions-api.ts](./group-permissions-api.ts) — Unified group grant reads and atomic, group-instance conditional connector permission updates.
- [group-permissions-api.spec.ts](./group-permissions-api.spec.ts) — Permissions API tests.
- [group-permissions-forms.ts](./group-permissions-forms.ts) — Exact group identity validation for catalogue forms.
- [instance-configuration.ts](./instance-configuration.ts) — Instance settings contracts.
- [instance-configuration-api.ts](./instance-configuration-api.ts) — Instance settings HTTP adapter.
- [instance-configuration-api.spec.ts](./instance-configuration-api.spec.ts) — Instance settings API tests.
- [invocation-policy.ts](./invocation-policy.ts) — Tool invocation policy contracts.
- [Native setup contracts](./native-setup/domain.ts) — Validates installed connector reviews, nonsecret prefills and approval settings.
- [Native setup port](./native-setup/port.ts) — Browser review, approval and cancellation outcomes.
- [Native setup adapter](./native-setup/route.ts) — Same-origin requests with setup ID checks and safe credential challenges.
- [Native setup tests](./native-setup/route.test.ts) — Request boundaries, secret rejection and error mapping.
- [MCP setup handoff](./mcp-setup.ts) — Validates create suggestions, configuration proposals, approval credentials and terminal states.
- [MCP setup adapter](./mcp-setup-api.ts) — Same-origin review, approval, cancellation and scoped registration headers.
- [MCP handoff tests](./mcp-setup-api.test.ts) — Request privacy, setup binding and create header isolation.
- [mcp-endpoint-setup.ts](./mcp-endpoint-setup.ts) — MCP registry search and endpoint access contracts.
- [mcp-endpoint-setup-api.ts](./mcp-endpoint-setup-api.ts) — Registry search and endpoint access HTTP adapter.
- [mcp-endpoint-setup-api.test.ts](./mcp-endpoint-setup-api.test.ts) — Endpoint setup route and wire contract tests.
- [Portable connectors](./portable-connectors/README.md) — Validated submission summaries, configuration, pinned tools, and runtime administration.
- [selected-detail-facade.ts](./selected-detail-facade.ts) — Workspace detail selection and failures.
- [selected-detail-facade.test.ts](./selected-detail-facade.test.ts) — Selected detail tests.
- [tool-activation-reconciliation.ts](./tool-activation-reconciliation.ts) — Policy conflict decoding and authoritative save-failure presentation.
- [tool-activation-reconciliation.test.ts](./tool-activation-reconciliation.test.ts) — Save reconciliation tests.
- [tool-output-schema.ts](./tool-output-schema.ts) — Declared output schema normalization.
- [tool-output-schema.test.ts](./tool-output-schema.test.ts) — Output schema tests.
- [filesystem](./filesystem/README.md) — Root filesystem access administration.
- [Filesystem system settings](./system-settings/filesystem-settings-route.ts) — Validated read, set, and reset operations for the instance approval policy.
- [Provider group mappings](./system-settings/provider-group-mappings-route.ts) — Validated read, set, and reset operations for stored OAuth claim-to-group mappings.
- [groups](./groups/README.md) — Shared group catalogue.
- [Agent tokens](./agent-tokens/README.md) — Public MCP agent token lifecycle contracts and HTTP adapter.
- [Skill sources](./skill-sources/README.md) — GitHub source settings, revision-checked saves, and editor state.
- [Skill grants](./skill-grants/README.md) — Published skill metadata and stored assignments for a selected group.
- [infrastructure](./infrastructure/README.md) — Transport and API composition.
- [operations](./operations/README.md) — Browser mutation dispatch.
- [Personal MCP servers](./personal-mcp-servers/README.md) — Personal server registration, policy and pre-publication OAuth setup.
