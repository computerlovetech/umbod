---
type: Software Module
title: Core messaging
description: Transactional event streams for runtime synchronization and routed delivery.
---

# Runtime events

- [Runtime stream](stores/event_stream.py) — Runtime-only event appends and replay, independent of routed delivery.
- [Runtime checkpoints](stores/checkpoints.py) — Durable consumer positions for runtime reconciliation.

# Shared feed subscriptions

- [Subscribe permission](subscription_grants.py) — Publisher-managed assignments and effective access from direct grants or current registered groups, independent of routed reads.
- [Direct assignments](stores/subscription_grants.py) — Store exact publisher and recipient identities in the caller’s transaction.

# Routed events

- [Event router](router.py) — Resolve destinations before publication and capture a stream position before loading fresh read grants.
- [Routing and read policies](routing_policy.py) — Independent ports for selecting delivery destinations and resolving current feed access.
- [Explicit routing policies](explicit_routing.py) — Pass through destinations only for trusted internal producers; never wire this policy to user-facing publication.
- [Occurrence and destination models](routed_events.py) — Separate event origins from private inbox, channel, and shared-feed delivery.
- [Feed access rules](routed_access.py) — Apply trusted current grants and their history boundaries at read time. Capture the stream position before loading grants.
- [Routed stream port](ports.py) — Publish through explicit destinations and read one authorized feed at a time.
- [Routed stream](stores/routed_events.py) — Persist one occurrence and all its delivery links atomically.
