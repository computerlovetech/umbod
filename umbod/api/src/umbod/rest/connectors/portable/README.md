---
type: Software Module
title: Portable connector administration REST
description: Administrator inventory, configuration checks, publication, revision review and application, activation, invocation policy, and runtime diagnostics.
---

# REST interface

- [Canonical routes](./routes.py) — Manages connector configuration and HTTP authentication, revision review and application, publication, and tool activation.
- [Setup handoff routes](./setup_routes.py) — Reviews, approves, and cancels individual HTTP target setups in packaged Local without publishing the connector.

# Files
- [dependencies.py](./dependencies.py) — Administrator authorization, stable caller identity for revision routes, and request-scoped catalog, readiness, and state composition.
- [diagnostics.py](./diagnostics.py) — Reports unavailable post-save readiness checks without configuration data.
- [models.py](./models.py) — Inventory, tool declarations, revision reviews, and HTTP authentication metadata with write-only bearer tokens.
- [request_body.py](./request_body.py) — Bounds portable request bodies and rejects ambiguous JSON.
- [runtime.py](./runtime.py) — Owns the lazy bounded draft validator and offline runtime pools for the application lifespan.
- [setup_dependencies.py](./setup_dependencies.py) — Checks Local administrator identity, workspace origin, and the authoring switch before composing the encrypted setup service.
- [setup_errors.py](./setup_errors.py) — Defines safe setup failure responses without request data.
- [setup_models.py](./setup_models.py) — Maps review outcomes and allowlists validation field names without echoing approval input.
- [setup_privacy.py](./setup_privacy.py) — Sets no-store and no-referrer headers and avoids exposing setup URLs through redirects.
