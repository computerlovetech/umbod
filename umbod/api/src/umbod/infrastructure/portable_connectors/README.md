---
type: Software Module
title: Portable connector sandbox adapter
description: Monty sessions, offline validation and checks, and the host-side HTTPS adapter.
---

# Files

- [sandbox.py](./sandbox.py) — Bounded sessions, curated SDK mount, single HTTP callback, and host decoding of tagged tool results.
- [offline.py](./offline.py) — Managed-tool runtime pool with a denying default transport.
- [https.py](./https.py) — Pinned HTTPS with bounded binary and multipart transfers, late credentials, selected headers and token echo protection.
- [oauth.py](./oauth.py) — Exchanges client credentials over the approved HTTPS connection and validates Bearer token responses outside the sandbox.
- [draft_validator.py](./draft_validator.py) — Draft loading and manifest diagnostics in fresh sessions without host callbacks.
- [draft_manifest_worker.py](./draft_manifest_worker.py) — Validates bounded manifest JSON and returns a detached metadata snapshot without receiving source.
- [handler_signatures.py](./handler_signatures.py) — Checks decorated async handlers against the SDK calling contract without executing connector code.
- [draft_imports.py](./draft_imports.py) — Bounded advisory inspection of imports inside handlers.
- [Portable connector core](../../core/connectors/portable/README.md) — Manifest validation, invocation lifecycle, and HTTP grants.
