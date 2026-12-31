---
type: Software Module
title: Typed grants
description: Resource-typed assignments bound to registered targets, separate from effective authorization.
---

# Files

- [Public API](./__init__.py) — Assignment models and the grant reader port.
- [Models](./models.py) — Common assignments. Each resource kind supplies stable, reversible JSON identity fields and its own allowed actions.
- [Ports](./ports.py) — Read assignments for an exact grant target; domains own eligibility checks.
- [Contracts](./contracts.py) — Register eligible domains, activation, safe directories, membership resolution and optional authentication independently.
- [Registry](./registry.py) — Compose one immutable identity collection for grant resolution, reserved bearer detection and public MCP.
- [Agent registration](../identity/agent_target.py) — Resolve exact memberships and verify active credentials for an authenticating recipient.
- [User registration](../identity/user_target.py) — Bind replacement grants to an observed user ID in the configured upstream issuer, without a managed login.
- [Group registration](../groups/target.py) — Resolve an exact group instance without bearer authentication.
- [Sources](./sources.py) — Resolve direct targets and current registered group instances in one session; preserve group-only callers.
- [Authorization](./authorization.py) — Verify managed credentials, expiry and current memberships in a single read session.
- [Gates](./gates.py) — Store raw opt-in markers and apply simple domain gates.
- [Lifecycle](./lifecycle.py) — Remove exact node ACLs across issuers, assignments, exposure, gates and revisions in one transaction without resolving the deleted recipient.
- [Store](./store.py) — Validate canonical identities and derived scopes; read and revoke assignments in the caller's transaction.
- [Schema](./schema.py) — Separate the five-field grant identity from the indexed resource scope.
- [Group usage](./group_usage.py) — Check shared assignments before deleting a group alongside the existing domain-specific checks.

# Existing storage adapters

- [Skills](../skills/README.md) — Read approved skill assignments from the shared grant table.
- [Connector permissions](../permissions/README.md) — Read connector-wide and per-capability assignments from the existing permission tables.
- [Filesystem](../filesystem/README.md) — Keep group policies canonical and store managed shared-namespace bundles separately from the filesystem opt-in marker.
