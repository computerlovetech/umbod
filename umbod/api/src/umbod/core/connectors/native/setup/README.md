---
type: Software Module
title: Native connector setup
description: Browser-confirmed settings for installed native connectors.
---

# Review lifecycle

- [Public API](./__init__.py) — Native setup service and receipt types.
- [Models](./models.py) — Field metadata, public receipts and browser-only settings.
- [Service](./service.py) — Revision checks, replay, cancellation, expiry and atomic approval.
- [Configuration](./configuration.py) — Setup field restrictions, review snapshots and encrypted installation of checked settings.
- [Native validation](../validation.py) — Shared scalar normalization, retained credential safeguards and isolated registry checks for saves and approvals.
- [Configuration generations](../../../configuration/persistence/stores/service.py) — Encrypted settings writes and deletions atomically advance revisions and publish change events.
- [Storage](../../native_setup_schema.py) — Pending suggestions and terminal records shared across deployments.
