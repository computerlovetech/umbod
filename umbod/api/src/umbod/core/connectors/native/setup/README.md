---
type: Software Module
title: Native connector setup
description: Browser-confirmed settings for installed native connectors.
---

# Review lifecycle

- [Public API](./__init__.py) — Native setup service and receipt types.
- [Models](./models.py) — Field metadata, public receipts and browser-only settings.
- [Service](./service.py) — Revision checks, replay, cancellation, expiry and atomic approval.
- [Configuration](./configuration.py) — Scalar schema validation, saved credential protection and encrypted configuration writes.
- [Configuration generations](../../../configuration/persistence/stores/service.py) — Encrypted settings writes and deletions atomically advance revisions and publish change events.
- [Storage](../../native_setup_schema.py) — Pending suggestions and terminal records shared across deployments.
