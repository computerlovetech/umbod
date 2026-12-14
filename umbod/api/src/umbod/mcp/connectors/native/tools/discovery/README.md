---
type: Software Module
title: "Native tool discovery"
description: "Search and manifest adapters for connector capability discovery."
---

# Files

- [__init__.py](./__init__.py) — Package exports.
- [manifest.py](./manifest.py) — Connector-domain manifests.
- [search.py](./search.py) — Candidate ranking contracts.
- [tools.py](./tools.py) — Search and manifest registration.

# Architecture

- [ADR-008](../../../../../../../../project/architecture-records/ADR-008-event-synchronized-tool-runtime.md) — Required event-synchronized discovery architecture; projections are not invocation authority and cross-worker updates are not instantaneous.
