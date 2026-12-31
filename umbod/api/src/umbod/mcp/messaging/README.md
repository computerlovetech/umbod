---
type: Software Module
title: "MCP messaging"
description: "Durable event delivery and lifecycle synchronization of MCP runtime projections."
---

# Files

- [__init__.py](./__init__.py) — Package exports.
- [lifecycle.py](./lifecycle.py) — Per-server adapter selection, bootstrap and background projection shutdown.
- [projection.py](./projection.py) — Bootstrap, replay, synchronization health, and stage-specific failure signals.
- [transport.py](./transport.py) — Reads runtime events over HTTP or from storage, including invocation policy changes.

# Architecture

- [ADR-008](../../../../../project/architecture-records/ADR-008-event-synchronized-tool-runtime.md) — Required event-synchronized discovery architecture; projections are not invocation authority and cross-worker updates are not instantaneous.
