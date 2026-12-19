---
type: Software Module
title: Portable connector administration REST
description: Administrator configuration checks, revision review and application, and runtime diagnostics.
---

# REST interface

- [Canonical routes](./routes.py) — Registers target routes and manages runtime state, revision review and application.
- [target_interfaces.py](./target_interfaces.py) — Composes typed target adapters, request limits, approval mappings and revision inputs.
- [http_routes.py](./http_routes.py) — Registers the HTTP authentication read, replacement and removal endpoints.
- [http_models.py](./http_models.py) — HTTP authentication metadata, write-only credentials, safe error locations and revision dependencies.
- [Setup handoff routes](./setup_routes.py) — Maps portable reviews, validates approvals and handles explicit publication against the reviewed revision.

# Files
- [dependencies.py](./dependencies.py) — Resolves administrator identity and injects request-scoped stores into shared portable administration.
- [diagnostics.py](./diagnostics.py) — Reports unavailable post-save readiness checks without configuration data.
- [models.py](./models.py) — Tool declarations and revision requests and responses.
- [request_body.py](./request_body.py) — Bounds portable request bodies and rejects ambiguous JSON.
- [setup_dependencies.py](./setup_dependencies.py) — Checks workspace identity, workspace origin, and the authoring switch before composing the encrypted setup service.
- [setup_errors.py](./setup_errors.py) — Defines safe setup failure responses without request data.
- [setup_models.py](./setup_models.py) — Maps review outcomes, validates per-target authentication, and limits error locations to known targets and fields.
- [setup_privacy.py](./setup_privacy.py) — Sets no-store and no-referrer headers and avoids exposing setup URLs through redirects.
