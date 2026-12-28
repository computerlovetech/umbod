---
type: Software Module
title: Core messaging
description: Transactional event streams for runtime synchronization and routed delivery.
---

# Runtime events

- [Runtime stream](stores/event_stream.py) — Runtime-only event appends and replay, independent of routed delivery.
- [Runtime checkpoints](stores/checkpoints.py) — Durable consumer positions for runtime reconciliation.

# Event replay

- [Event reader](event_reader.py) — Declare subscription contracts and project authorized journal pages into public occurrences.
- [Event service](event_service.py) — Page authorized journal rows, enforcing age limits and replay boundaries.
- [Routed declarations](routed_declarations.py) — Define criteria and public payloads for inbox, channel and feed subscriptions.
- [Event cursors](event_cursor.py) — Encode and validate opaque positions against provider-specific subscription bindings.
- [Routed provider](routed_provider.py) — Resolve authorized inbox, channel and publisher subscriptions and deliver events with stable opaque IDs.

# Feed subscriptions

- [Subscribe permission](subscription_grants.py) — Manage channel and shared-feed assignments and assemble current grant evidence for a routed reader.
- [Grant boundaries](grant_boundaries.py) — Record and read per-assignment activation positions in private journal streams.
- [Direct assignments](stores/subscription_grants.py) — Store exact publisher and recipient identities in the caller’s transaction.

# Shared journal

- [Journal](journal.py) — Append opaque documents and replay exact topics in the caller’s session, with global positions and independent stream heads.
- [Journal tables](stores/routed_schema.py) — Existing occurrence, delivery and head records shared by all journal streams.

# Routed events

- [Event router](router.py) — Resolve destinations before publication and capture a stream position before loading fresh read grants.
- [Routing and read policies](routing_policy.py) — Independent ports for selecting delivery destinations and resolving current feed access.
- [Explicit routing policies](explicit_routing.py) — Pass through destinations only for trusted internal producers; never wire this policy to user-facing publication.
- [Occurrence and destination models](routed_events.py) — Separate event origins from private inbox, channel, and shared-feed delivery.
- [Feed access rules](routed_access.py) — Apply trusted current grants and their history boundaries at read time. Capture the stream position before loading grants.
- [Routed stream port](ports.py) — Publish through explicit destinations and read one authorized feed at a time.
- [Routed stream](stores/routed_events.py) — Authorize feed reads and translate routed events and destination keys to and from the journal.
