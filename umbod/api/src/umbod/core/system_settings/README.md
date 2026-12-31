---
type: Software Module
title: System Settings
description: Instance-wide settings management, provider group mappings, and effective approval policy.
---

# Files

- [Provider group mappings](./provider_group_mappings/README.md) — Provider values, Umbod group targets, and settings precedence.
- [__init__.py](./__init__.py) — Public settings API and service composition.
- [errors.py](./errors.py) — Management permission, operation, revision conflict, and storage failures.
- [models.py](./models.py) — Sparse settings, typed namespace operations, and source-aware snapshots.
- [ports.py](./ports.py) — Read and write contracts. Readers return `UNSET` for absent configuration and raise `SettingsStorageUnavailable` for read or validation failures.
- [provider_exposure.py](./provider_exposure.py) — Projects the deployment mode onto revisioned group overrides and publishes changes to running workers.
- [group_exposure.py](./group_exposure.py) — Read one group’s provider choices and change a built-in override against the current registration and provider revision.
- [target_exposure.py](./target_exposure.py) — Reads immutable per-target choices, updates opt-ins and removes overrides on permanent target or connector deletion.
- [registry.py](./registry.py) — Registered key bindings, supported actions, namespace revisions, and conditional sparse edits.
- [schema.py](./schema.py) — Backend-neutral singleton schema and settings codec.
- [service.py](./service.py) — Administrator management and precedence for SDK authoring, filesystem access, and deletion approval.
- [store.py](./store.py) — Singleton reads and serialized compare-and-apply transactions.
