---
type: Software Module
title: Portable connector administration REST
description: Administrator inventory, configuration checks, publication, revision review and application, activation, invocation policy, and runtime diagnostics.
---

# REST interface

- [Canonical routes](./routes.py) — Manages connector configuration and HTTP authentication, revision dependency review and application, publication, and tool activation.
- [Setup handoff routes](./setup_routes.py) — Reviews, approves, or cancels connector setup and handles explicit publication against the reviewed revision.

# Files
- [dependencies.py](./dependencies.py) — Resolves administrator identity and injects request-scoped stores into shared portable administration.
- [diagnostics.py](./diagnostics.py) — Reports unavailable post-save readiness checks without configuration data.
- [models.py](./models.py) — Inventory, tool declarations, revision dependencies, authentication metadata and write-only credentials for administration and setup.
- [request_body.py](./request_body.py) — Bounds portable request bodies and rejects ambiguous JSON.
- [setup_dependencies.py](./setup_dependencies.py) — Checks workspace identity, workspace origin, and the authoring switch before composing the encrypted setup service.
- [setup_errors.py](./setup_errors.py) — Defines safe setup failure responses without request data.
- [setup_models.py](./setup_models.py) — Maps review outcomes, validates per-target authentication, and limits error locations to known targets and fields.
- [setup_privacy.py](./setup_privacy.py) — Sets no-store and no-referrer headers and avoids exposing setup URLs through redirects.
