---
type: Software Module
title: "Downstream MCP REST"
description: "Downstream MCP administration with separately mounted personal-user and callback delivery."
---

# Files

- [__init__.py](./__init__.py) — Package exports.
- [dependencies.py](./dependencies.py) — Request-scoped administration and route-specific registration handoffs for shared and personal connectors.
- [endpoint_access.py](./endpoint_access.py) — Admin pre-registration checks for anonymous MCP access and OAuth metadata.
- [errors.py](./errors.py) — Public error adaptation.
- [oauth.py](./oauth.py) — Shared OAuth administration.
- [personal_connections/](./personal_connections/README.md) — Personal selection and durable OAuth.
- [personal_oauth_metadata.py](./personal_oauth_metadata.py) — Administrator-only bounded, no-store creation discovery with request-scoped provider composition.
- [personal_oauth_setup.py](./personal_oauth_setup.py) — REST overview presentation and bounded setup checks using the shared personal OAuth administration service.
- [personal_tools.py](./personal_tools.py) — Administrator review and activation of discovered personal tool revisions.
- [personal_validation.py](./personal_validation.py) — Secret-safe write validation.
- [registry.py](./registry.py) — Administrator search of the official MCP registry.
- [preview_validation.py](./preview_validation.py) — Bounded request bodies and sanitized errors for no-store previews.
- [Presentation](./presentation.py) — Maps shared and personal connector summaries and details without exposing credentials.
- [review_access.py](./review_access.py) — Identifies a human reviewer from the authenticated caller and configured workspace origin.
- [routes.py](./routes.py) — Connector administration, personal OAuth saves and overviews, and optional setup handoff registration.
- [schemas.py](./schemas.py) — Administration transport models.
- [setup_approval.py](./setup_approval.py) — Dispatches shared and personal approvals by stored proposal type, validating private settings, confirmation and revision guards.
- [setup_routes.py](./setup_routes.py) — Projects personal creation and replacement reviews, shared updates and terminal receipts without exposing internal bindings.
