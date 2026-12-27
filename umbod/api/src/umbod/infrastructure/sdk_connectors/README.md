---
type: Software Module
title: SDK connector sandbox adapter
description: Monty sessions, offline validation and checks, and the host-side HTTPS adapter.
---

# Files

- [sandbox.py](./sandbox.py) — Bounded Monty sessions, curated SDK mount, capability dispatch and host decoding of tagged tool results.
- [source_mount.py](./source_mount.py) — Gives each Monty session a private read-only directory for helpers and text assets.
- [installed_selection.py](./installed_selection.py) — Strictly parses the generation and explicit package and directory selection for data-only startup.
- [installed_sources.py](./installed_sources.py) — Reads source projects and recorded distributions without importing connector code.
- [source_files.py](./source_files.py) — Anchors file access and checks path identity, file type and import-path separation.
- [bindings.py](./bindings.py) — Maps trusted target keys to Monty external modules for explicitly bound invocations.
- [offline.py](./offline.py) — Managed capability runtime pool with a denying default transport.
- [authenticated_http.py](./authenticated_http.py) — Revalidates access and injects approved credentials for sandbox operations and explicit host tests.
- [https.py](./https.py) — Pinned HTTPS with bounded binary and multipart transfers, late credentials, selected headers and token echo protection.
- [oauth.py](./oauth.py) — Exchanges client credentials over the approved HTTPS connection and validates Bearer token responses outside the sandbox.
- [draft_validator.py](./draft_validator.py) — Reconstructs draft declarations from registered authoring options in fresh sessions without host callbacks.
- [draft_manifest_worker.py](./draft_manifest_worker.py) — Validates bounded manifest JSON and returns detached v2 and v3 snapshots without receiving source.
- [handler_signatures.py](./handler_signatures.py) — Checks direct handler declarations and extracts signature facts without importing the source.
- [draft_imports.py](./draft_imports.py) — Bounded advisory inspection of imports inside handlers.
- [SDK connector core](../../core/connectors/sdk/README.md) — Manifest validation, invocation lifecycle, and HTTP grants.
