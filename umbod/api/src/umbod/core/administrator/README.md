---
type: Software Module
title: Core administrator operations
description: Transport-neutral administrator discovery, inspection and changes.
---

# Shared operations

- [Public contracts](./__init__.py) — Administrator operations and models exposed to callers.
- [Access](./access.py) — Enforce required administrator group membership before dispatch.
- [Operations](./operations.py) — Coordinate discovery, connector and group inspection, configuration updates, permission patches and namespace changes.
- [Model base](./base.py) — Shared administrator request and response constraints.
- [Models](./models.py) — Connector inventory, SDK references and observed user searches.
- [Discovery ports](./ports.py) — Inventory, registered groups, assignable targets and observed user search.

# Group grants

- [Assignments](./grants/assignments.py) — Select stored grants and represent exact assignments and typed write outcomes.
- [Group grants](./grants/group_grants.py) — Read combined or filtered assignments and their group instance for Admin MCP.
- [Group targets](./grants/target_groups.py) — Resolve exact group registrations and read connector, skill or filesystem assignments for the selected domain.
- [Patches](./grants/patches.py) — Validate skill, connector, capability, exposure and namespace changes.
- [Policy changes](./grants/policy_changes.py) — Authorize registered-group patches and dispatch typed skill, connector and namespace changes.
- [Grant ports](./grants/ports.py) — Snapshot reader for registered groups and their filtered assignments.

# Connector lifecycle

- [Inventory](./connectors/inventory.py) — Lists downstream MCP and managed SDK connectors with safe installed delivery metadata.
- [Publication](./connectors/publication.py) — Dispatches publication and withdrawal to the selected publisher.
- [Deletion](./connectors/deletion.py) — Check grants and bind workspace and MCP deletion to the reviewed connector snapshot.

# Connector configuration

- [Configuration service](./connector_configuration/service.py) — Route configuration reads and updates to their respective collaborators.
- [Configuration models](./connector_configuration/models.py) — Administrator principals, connector references, configurable state and desired changes.
- [Configuration catalogue](./connector_configuration/catalog.py) — Lookup contract for connector presence, capabilities and direct tool requirements.
- [Configuration reader](./connector_configuration/reader.py) — Assemble current connector configuration from the catalogue and stored settings.
- [Configuration mutation](./connector_configuration/mutation.py) — Commit downstream connector controls, exact group changes and exposure overrides together.
- [Managed configuration](./connector_configuration/managed.py) — Rechecks authority and active state while applying reversible managed connector changes together.
- [Managed permissions](./connector_configuration/managed_permissions.py) — Inspect assignments, validate group registrations and combine per-group changes against one connector exposure revision.
- [Capability management](./connector_configuration/capabilities.py) — Validate connector-specific changes and return selected capabilities, description overrides and exposure policies.
- [Capability catalogue](./connector_configuration/capability_catalog.py) — Combine declarations with activation and invocation settings for requested sections.
- [Capability mutation](./connector_configuration/capability_mutation.py) — Apply revision checks, settings and change events in one transaction shared by REST and MCP.

# Skills

- [Discovery](./skills/discovery.py) — Filter and page approved skill metadata, optionally with one registration's direct grants.
- [Ownership](./skills/ownership.py) — Identify verified source proposers and reviewers across REST and MCP.

# Reviews and interaction

- [Action reviews](./action_reviews/README.md) — Bind administrator actions to a review, revalidate the target and recover the outcome.
- [Human interaction](./human_interaction/README.md) — Recover administrator interactions and select a secure mechanism for fresh attempts.
