---
type: Software Module
title: "Native tool runtime"
description: "Native exposure, discovery projections and lifecycle-owned reconciliation."
---

# Files

- [__init__.py](./__init__.py) — Package exports.
- [native_capabilities.py](./native_capabilities.py) — Discovery and execution adapters.
- [ports.py](./ports.py) — Tool exposure contracts and reconciliation results.
- [registry.py](./registry.py) — Native gateway provider, tool name claims, activation reconciliation and authoritative execution admission.
- [state.py](./state.py) — In-memory tool state keyed by connector and operation.

# Architecture

- [ADR-008](../../../../../../../../project/architecture-records/ADR-008-event-synchronized-tool-runtime.md) — Required event-synchronized discovery architecture; projections are not invocation authority and cross-worker updates are not instantaneous.
