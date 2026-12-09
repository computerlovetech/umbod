---
type: Software Module
title: Explicit group grants
description: Resource-typed assignments bound to registered group instances, separate from effective authorization.
---

# Files

- [Public API](./__init__.py) — Assignment models and reader and writer ports.
- [Models](./models.py) — Common assignments. Each resource kind supplies stable, reversible JSON identity fields and its own allowed actions.
- [Ports](./ports.py) — Exact assignment reads and changes; domains own eligibility checks and serialized write transactions.
- [Store](./store.py) — Persist or revoke shared-table assignments and clean up one exact resource within the caller's transaction.
- [Schema](./schema.py) — Shared assignment table keyed by group instance, resource kind, canonical resource identity, and action.
- [Group usage](./group_usage.py) — Check shared assignments before deleting a group alongside the existing domain-specific checks.

# Existing storage adapters

- [Skills](../skills/README.md) — Read approved skill assignments from the existing skills grant table.
- [Connector permissions](../permissions/README.md) — Read connector-wide and per-capability assignments from the existing permission tables.
- [Filesystem](../filesystem/README.md) — Read explicit node and shared-namespace assignments without changing filesystem policy.
