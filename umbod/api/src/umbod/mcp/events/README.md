---
type: Software Module
title: MCP Events
description: Public Events extension for polling filesystem changes and addressed communications.
---

# Files

- [__init__.py](./__init__.py) — Public server extension export.
- [extension.py](./extension.py) — Modern list and poll dispatch, request authorization and protocol errors.
- [registry.py](./registry.py) — Exact name registration and caller-specific discovery across adapters.
- [schemas.py](./schemas.py) — Common request validation, descriptors, occurrences and poll results.
- [filesystem.py](./filesystem.py) — File and directory event contracts, visibility and access denial mapping.
- [routed.py](./routed.py) — Verified inbox, channel and shared feed subscriptions and payload rendering.

# Related modules

- [Public app](../public_app.py) — Shares one polling service across both providers; each poll opens its own authorized stream.
- [Filesystem events](../../core/filesystem/events/README.md) — Filesystem authorization and change visibility.
- [Messaging](../../core/messaging/README.md) — Shared replay, cursor binding and routed delivery policy.
