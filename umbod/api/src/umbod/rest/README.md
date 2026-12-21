---
type: Software Module
title: "REST boundary"
description: "FastAPI delivery for administration, authenticated users, system endpoints and telemetry."
---

# Files

- [setup_privacy.py](./setup_privacy.py) — Prevent caching, referrer disclosure and redirects on private administration reviews.
- [action_reviews.py](./action_reviews.py) — Group and shared namespace deletion preparation and shared authenticated review inspection, browser navigation and decisions.
- [config.py](./config.py) — REST, CORS, authentication, and user profile settings.
- [__init__.py](./__init__.py) — Deferred package exports preserving original owner identities.
- [activity/](./activity/README.md) — Personal and administrator operation reports, conversations, usage and collection health.
- [admin_overview/](./admin_overview/README.md) — Overview metadata summary.
- [agent_behaviour/](./agent_behaviour/README.md) — Published behaviour configuration and administrator-only self-report inspection.
- [skills/](./skills/README.md) — Administrator-only source configuration, publication, and group skill grants.
- [agent_tokens/](./agent_tokens/README.md) — Administrator lifecycle endpoints for MCP-only agent tokens.
- [authentication/](./authentication/) — Authentication and cookie safeguards.
- [authentication/access_tokens.py](./authentication/access_tokens.py) — Scoped access checks for workspace JWTs and personal tokens with verified owner resolution.
- [authentication/membership.py](./authentication/membership.py) — Shared request-scoped caller snapshot for group authorization.
- [connectors/](./connectors/README.md) — Connector administration and personal delivery.
- [dependencies.py](./dependencies.py) — Shared dependency providers.
- [errors.py](./errors.py) — Sanitized unexpected errors for personalized API responses.
- [factories.py](./factories.py) — Adapter composition and lazy personal catalogue store wiring.
- [filesystem/](./filesystem/README.md) — User namespace browsing, item sharing, creation, uploads and downloads.
- [filesystem_administration/](./filesystem_administration/README.md) — Shared namespace administration.
- [groups/](./groups/README.md) — Group catalogue administration.
- [identity_directory/](./identity_directory/README.md) — Verified observation capture and administrative searches.
- [install/](./install/README.md) — Public instance-configured installer scripts and Codex/Claude Code package downloads.
- [instance_configuration/](./instance_configuration/) — Client-visible instance settings.
- [main.py](./main.py) — Application assembly and mounts.
- [mcp_permissions/](./mcp_permissions/README.md) — Group-to-capability permissions.
- [metrics/](./metrics/) — API instrumentation and application-owned recorder, exposition and listener contracts.
- [pagination.py](./pagination.py) — Opt-in collection pages, caller-bound continuation validation and shared query contracts.
- [proxies.py](./proxies.py) — Deferred bindings.
- [settings.py](./settings.py) — REST settings.
- [system/](./system/) — Internal state, events and health.
- [system_settings/](./system_settings/README.md) — Administrator settings sections and deployment defaults.
- [telemetry/](./telemetry/README.md) — OTLP receiver.
- [telemetry_setup/](./telemetry_setup/README.md) — Authenticated discovery of the instance-configured public logs endpoint.
- [personal_access_tokens/](./personal_access_tokens/README.md) — General token issuance with explicit resource permissions and owner-scoped lifecycle management.
- [user_catalogue/](./user_catalogue/README.md) — Cross-kind user catalogue.
- [users/](./users/) — Unified authenticated profile, UI capabilities and profile enrichment.

# Related links

- [Hosting boundary](../hosting/README.md) — Supported composition API.
