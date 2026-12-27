---
type: Software Module
title: SDK connector administration REST
description: Administrator configuration checks, revision review and application, and runtime diagnostics.
---

# REST interface

- [Canonical routes](./routes.py) — Manages runtime state, revision review and application.
- [connection_probe.py](./connection_probe.py) — Authenticated administrator POST for the saved connection, guarded by its configuration revision.
- [configuration.py](./configuration.py) — Reads publication, settings and target metadata together for a revision-guarded workspace review.
- [binding_reviews.py](./binding_reviews.py) — Validates workspace settings and target edits and supplies the review service and deferred settings check.
- [target_interfaces.py](./target_interfaces.py) — Composes typed target adapters, request limits, approval mappings and revision inputs.
- [http_models.py](./http_models.py) — HTTP authentication metadata, write-only credentials, safe error locations and revision dependencies.
- [Setup handoff routes](./setup_routes.py) — Maps reviews and validates approvals. The setup publication route checks the reviewed revision and saved receipt.

# Files
- [dependencies.py](./dependencies.py) — Resolves administrator identity and injects request-scoped stores into shared SDK administration.
- [diagnostics.py](./diagnostics.py) — Injects the application failure channel for SDK revision operations.
- [models.py](./models.py) — Capability declarations and revision contracts for shared drafts and installed deliveries.
- [request_body.py](./request_body.py) — Bounds SDK request bodies and rejects ambiguous JSON.
- [setup_dependencies.py](./setup_dependencies.py) — Composes browser setup with workspace identity, origin checks and current access controls.
- [setup_errors.py](./setup_errors.py) — Defines safe setup failure responses without request data.
- [setup_models.py](./setup_models.py) — Maps review outcomes, validates per-target authentication, and limits error locations to known targets and fields.
