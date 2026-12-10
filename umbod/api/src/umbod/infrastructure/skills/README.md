---
type: Software Module
title: GitHub skill snapshots
description: Read bounded skills and supporting files from one public or private GitHub commit.
---

# Files

- [Composition](./composition.py) — Open a request-owned hardened client without ambient credentials.
- [Snapshot reader](./github.py) — Verify a repository location or import immutable skill files from a resolved commit without executing them.
- [Extension format](./extension_format.py) — Validate and adapt exact skill file bytes for the FastMCP Skills extension.
- [GitHub App access](./github_app.py) — Resolve a saved connection and verify repository identity with a short-lived installation token.
- [GitHub App private keys](./github_app_secrets.py) — Use the existing encrypted file store with an isolated namespace and connection-bound credentials.
- [GitHub HTTP](./github_http.py) — Fixed trusted origins, scoped token exchange, streamed response limits, and typed upstream failures.
- [Tree planning](./github_tree.py) — Locate skill roots, validate tree entries, and enforce imported file and byte limits before downloading.
