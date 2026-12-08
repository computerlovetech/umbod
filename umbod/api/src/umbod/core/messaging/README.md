---
type: Software Module
title: Core messaging
description: Transactional event streams with separate runtime and recipient delivery.
---

# Runtime events

- [Runtime stream](stores/event_stream.py) — Runtime-only event appends and replay, independent of recipient delivery.
- [Runtime checkpoints](stores/checkpoints.py) — Durable consumer positions for runtime reconciliation.

# Recipient events

- [Audience and caller models](recipients.py) — Supply a verified caller and exact group instances captured with membership, not group names supplied by a request.
- [Delivery port](ports.py) — Append an addressed event and read one authorized audience at a time.
- [Recipient stream](stores/recipient_events.py) — Append within a producer transaction or read authorized, type-filtered pages without using the runtime feed.
