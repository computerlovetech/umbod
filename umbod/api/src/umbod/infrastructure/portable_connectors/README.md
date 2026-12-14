---
type: Software Module
title: Portable connector sandbox adapter
description: Monty sessions, offline validation and checks, and the host-side HTTPS adapter.
---

# Files

- [sandbox.py](./sandbox.py) — Bounded sessions, curated SDK bootstrap mount, and invocation with a single host callback.
- [offline.py](./offline.py) — Managed-tool runtime pool with a denying default transport.
- [https.py](./https.py) — Origin-pinned HTTPS transport for raw and declared operations with verified TLS, validated headers, late credential injection, and token echo protection.
- [draft_validator.py](./draft_validator.py) — Draft loading and manifest diagnostics in fresh sessions without host callbacks.
- [draft_manifest_worker.py](./draft_manifest_worker.py) — Validates bounded manifest JSON and returns a detached metadata snapshot without receiving source.
- [handler_signatures.py](./handler_signatures.py) — Checks decorated async handlers against the SDK calling contract without executing connector code.
- [draft_imports.py](./draft_imports.py) — Bounded advisory inspection of imports inside handlers.
- [Portable connector core](../../core/connectors/portable/README.md) — Manifest validation, invocation lifecycle, and HTTP grants.
