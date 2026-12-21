---
type: Software Module
title: Administrator operation catalog
description: Domain handlers and registration for discovery, inspection and changes.
---

# Files

- [revisions.py](./revisions.py) — Portable revision status, offline comparison, direct application and pinned workspace review handoffs.
- [__init__.py](./__init__.py) — Combines domain registrations into the three tool registries. Add new domains here, not in the dispatcher.
- [github_apps.py](./github_apps.py) — List saved GitHub App connection identities without credential access.
- [skill_lifecycle.py](./skill_lifecycle.py) — Validate registered source definitions, publish reviewed candidates and confirm deletion.
- [skill_setup.py](./skill_setup.py) — Prepare browser review and recover shared setup status without exposing the proposal or authorizing a save.
- [skill_sources.py](./skill_sources.py) — Discover types and sources, inspect publication status and stage a preview without publishing.
- [discovery.py](./discovery.py) — Connector and group inventory, permission targets, published skills, registry search, observed users and namespaces.
- [connectors.py](./connectors.py) — Connector inspection, publication and configuration contracts, including portable tool policies and connector-wide description changes.
- [bindings.py](./bindings.py) — Adds pinned binding readiness and setup requirements to configuration reads. Registers version-bound removal as a direct, human-confirmed configuration change.
- [deletion.py](./deletion.py) — Direct deletion with native confirmation or one secure GUI handoff for downstream MCP and managed portable connectors.
- [interactions.py](./interactions.py) — Administrator-only inspection of shared deletion review status and receipts.
- [downstream.py](./downstream.py) — Anonymous connectivity, local authentication status, personal OAuth setup checks and shared catalog refresh.
- [exposure.py](./exposure.py) — Internal provider exposure and personal tool activation.
- [provider_group_mappings.py](./provider_group_mappings.py) — Observed group discovery, mapping inspection, reversible updates and the direct-only reset variant.
- [groups.py](./groups.py) — Membership-independent group metadata, grants and confirmed deletion.
- [namespaces.py](./namespaces.py) — Shared namespace creation, revision-checked replacement and confirmed deletion.

# Related modules

- [Registry](../registry.py) — Register a typed async handler with discover, inspect or change. Its request literal and return annotation define both schemas.
- [Services](../services.py) — Inject dependencies at composition. Handlers receive services, the current principal and a validated request.
