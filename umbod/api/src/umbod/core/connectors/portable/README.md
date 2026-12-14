---
type: Software Module
title: Portable connector core
description: Shared administrator drafts, exact-revision managed submissions, and bounded sandboxed tool execution.
---

# Files

- [drafts/](./drafts/README.md) — Collaborate on immutable source revisions without executing them.
- [draft_validation/](./draft_validation/README.md) — Inspect a saved revision separately and return author-facing compatibility diagnostics.
- [managed/](./managed/README.md) — Administrator-owned submission, pinned source, and readiness for portable tools.
- [setup/](./setup/README.md) — Review settings and HTTP target changes together in the browser without passing credentials through MCP.
- [runtime.py](./runtime.py) — Offline preparation and sandboxed invocation with a host-injected HTTP transport.
- [contracts.py](./contracts.py) — Version 2 manifest, prepared connector snapshot, host grants, execution limits, and typed tool results with allowlisted failure codes.
- [ports.py](./ports.py) — Isolated sandbox session and HTTP callback contracts.
- [oauth.py](./oauth.py) — Shares token acquisition and caches expiring access tokens by target, revision and credential version.
- [validation.py](./validation.py) — Manifest and invocation validation with no network schema retrieval.
- [check_result.py](./check_result.py) — Validates offline check output and filters connector-authored feedback before it reaches administrators.
- [Monty adapter](../../../infrastructure/portable_connectors/README.md) — Fresh interpreter sessions for known, host-selected sources.
