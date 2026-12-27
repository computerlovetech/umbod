---
type: Software Module
title: SDK connector core
description: Shared administrator drafts, installed package deliveries, managed submissions and bounded sandbox execution of SDK capabilities.
---

# Files

- [drafts/](./drafts/README.md) — Collaborate on immutable source revisions without executing them.
- [draft_validation/](./draft_validation/README.md) — Inspect a saved revision separately and return author-facing compatibility diagnostics.
- [installed/](./installed/README.md) — Operator-selected package deliveries, stable identities and revision eligibility outside shared drafts.
- [managed/](./managed/README.md) — Whole-revision validation, review, pinned source and capability readiness.
- [setup/](./setup/README.md) — Review settings and HTTP target changes together in the browser without passing credentials through MCP.
- [settings.py](./settings.py) — Strict scalar inputs and type-sensitive comparison across setup and saved configuration.
- [queries.py](./queries.py) — Builds typed equality filters for SDK setup, inventory and revision storage.
- [targets/](./targets/README.md) — Host-selected execution strategies and invocation-scoped HTTP policy.
- [source.py](./source.py) — Validates complete connector revisions including icons, computes digests and verifies stored text.
- [input_budget.py](./input_budget.py) — Bounds argument size, depth, value count and validation work before invoking a tool.
- [runtime.py](./runtime.py) — Offline preparation, sandbox verification and dispatch of tools, uploads, prompts and resources.
- [connection_test.py](./connection_test.py) — Host authorization and safe outcomes for an explicit fixed GET probe.
- [contracts.py](./contracts.py) — Version 2 and 3 manifests, prepared snapshots, host grants, execution limits and typed tool results.
- [ports.py](./ports.py) — Isolated sandbox sessions with host-selected target bindings.
- [oauth.py](./oauth.py) — Shares token acquisition and caches expiring access tokens by target, revision and credential version.
- [validation.py](./validation.py) — Manifest and invocation validation with no network schema retrieval.
- [check_result.py](./check_result.py) — Validates offline check output and filters connector-authored feedback before it reaches administrators.
- [Monty adapter](../../../infrastructure/sdk_connectors/README.md) — Fresh interpreter sessions for known, host-selected sources.
