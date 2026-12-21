---
type: Software Module
title: Core administrator operations
description: Transport-neutral administrator discovery, inspection and changes.
---

# Modules

- [Deletion reviews](./deletion_reviews/README.md) — Bind deletion attempts to one review, revalidate the target and recover the outcome.

- [Human interaction](./human_interaction/README.md) — Recover administrator interactions and select a secure mechanism for fresh attempts.

# Files

- [__init__.py](./__init__.py) — Public core administrator contracts.
- [connector_deletion.py](./connector_deletion.py) — Check all grants and bind workspace and MCP deletion to the reviewed connector snapshot.
- [operations.py](./operations.py) — Authorized workspace discovery, public MCP registry search, inspection and exact grant changes.
- [skill_setup.py](./skill_setup.py) — Identify verified source proposers and reviewers across REST and MCP.
- [skill_discovery.py](./skill_discovery.py) — Filter and page approved skill metadata, optionally with one registration's direct grants.
- [grant_assignments.py](./grant_assignments.py) — Exact stored group assignments and typed grant write outcomes.
- [group_grants.py](./group_grants.py) — Inspect stored grants and their group instance in one snapshot, and dispatch exact skill writes.
- [grant_patches.py](./grant_patches.py) — Shared validation and mapping of exact skill, connector, exposure and namespace changes.
- [grant_policy_changes.py](./grant_policy_changes.py) — Apply registered-group patches through skill, connector and namespace services.
- [models.py](./models.py) — Validated connector references, including namespaced portable IDs, user search and group permission patch contracts.
- [ports.py](./ports.py) — Dependencies for group, permission and identity directory operations, including exact grant reads and writes.
- [Native configuration](./native_configuration.py) — Checks candidates without saving and retains omitted credentials in a serialized, revision-checked write.
- [Native inventory](./native_inventory.py) — Reads available connector metadata, configuration presence and publication history without decrypting credentials.
- [connector_inventory.py](./connector_inventory.py) — Native, downstream MCP and managed portable inventory without credentials or upstream requests.
- [Publication](./publication.py) — Applies publication commands and checks native connector availability and saved configuration.
- [Capability management](./capabilities.py) — Validates connector-specific changes and returns selected capabilities, description overrides and provider exposure policies.
- [Capability catalogue](./capability_catalog.py) — Combines declarations with activation and invocation settings for the requested sections.
- [Capability mutations](./connector_configuration/capability_mutation.py) — Applies revision checks, settings and change events in one transaction shared by REST and MCP.
- [connector configuration models](./connector_configuration/models.py) — Capability configuration requests and state.
