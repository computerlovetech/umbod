---
type: Software Module
title: Core administrator operations
description: Transport-neutral administrator discovery, inspection and changes.
---

# Shared operations

- [Public contracts](./__init__.py) — Administrator operations and models exposed to callers.
- [Access](./access.py) — Enforce required administrator group membership before dispatch.
- [Operations](./operations.py) — Coordinate discovery, connector and group inspection, configuration updates, permission patches and namespace changes.
- [Models](./models.py) — Connector inventory, portable references, observed user searches and group permission patches.
- [Discovery ports](./ports.py) — Inventory, registered groups, assignable targets and observed user search.

# Group grants

- [Assignments](./grants/assignments.py) — Select stored grants and represent exact assignments and typed write outcomes.
- [Changes](./grants/changes.py) — Authorize grants and revocations for an exact assignment and group instance.
- [Group grants](./grants/group_grants.py) — Read assignments and their group instance in one snapshot and dispatch exact skill writes.
- [Patches](./grants/patches.py) — Validate skill, connector, capability, exposure and namespace changes.
- [Policy changes](./grants/policy_changes.py) — Apply registered-group patches through skill, connector and namespace services.
- [Grant ports](./grants/ports.py) — Contracts for permission reads, grant snapshots, exact writes and permission patches.

# Connector lifecycle

- [Inventory](./connectors/inventory.py) — List native, downstream MCP and managed portable connectors without credentials or upstream requests.
- [Native inventory](./connectors/native_inventory.py) — Read metadata, configuration presence and publication history without decrypting credentials.
- [Native configuration](./connectors/native_configuration.py) — Check candidates without saving and retain omitted credentials on revision-checked writes.
- [Publication](./connectors/publication.py) — Apply publication commands and check native connector availability and saved configuration.
- [Deletion](./connectors/deletion.py) — Check grants and bind workspace and MCP deletion to the reviewed connector snapshot.

# Connector configuration

- [Configuration service](./connector_configuration/service.py) — Route configuration reads and updates to their respective collaborators.
- [Configuration models](./connector_configuration/models.py) — Administrator principals, connector references, configurable state and desired changes.
- [Configuration catalogue](./connector_configuration/catalog.py) — Lookup contract for connector presence, capabilities and direct tool requirements.
- [Configuration reader](./connector_configuration/reader.py) — Assemble current connector configuration from the catalogue and stored settings.
- [Configuration mutation](./connector_configuration/mutation.py) — Coordinate capability and permission updates.
- [Capability management](./connector_configuration/capabilities.py) — Validate connector-specific changes and return selected capabilities, description overrides and exposure policies.
- [Capability catalogue](./connector_configuration/capability_catalog.py) — Combine declarations with activation and invocation settings for requested sections.
- [Capability mutation](./connector_configuration/capability_mutation.py) — Apply revision checks, settings and change events in one transaction shared by REST and MCP.

# Skills

- [Discovery](./skills/discovery.py) — Filter and page approved skill metadata, optionally with one registration's direct grants.
- [Ownership](./skills/ownership.py) — Identify verified source proposers and reviewers across REST and MCP.

# Reviews and interaction

- [Action reviews](./action_reviews/README.md) — Bind administrator actions to a review, revalidate the target and recover the outcome.
- [Human interaction](./human_interaction/README.md) — Recover administrator interactions and select a secure mechanism for fresh attempts.
