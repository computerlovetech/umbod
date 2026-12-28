---
type: Software Module
title: "Key-value infrastructure"
description: "In-memory key-value storage, request caches, encrypted files and webhook delivery state."
---

# Files

- [__init__.py](./__init__.py) — Package exports.
- [factory.py](./factory.py) — Driver and cache composition.
- [inmemory.py](./inmemory.py) — In-memory storage adapter.
- [encrypted_file.py](./encrypted_file.py) — Create the existing encrypted file-backed store for server credentials.
- [encrypted_webhooks.py](./encrypted_webhooks.py) — Encrypt and authenticate opaque webhook delivery state by collection, key and expiry.
- [webhook_records.py](./webhook_records.py) — Shared webhook table, active lookups, atomic writes and bounded cleanup.

# Related links

- [ADR-010](../../../../../project/architecture-records/ADR-010-key-value-storage-drivers.md) — Storage semantics and request-cache lifetime boundary.
