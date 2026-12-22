---
type: Software Module
title: Skill Source Administration
description: REST source configuration, manual sync, and exact group skill assignments.
---

# Files

- [Setup routes](./setup_routes.py) — Review, approve or cancel a skill source proposal as a verified administrator.
- [Action reviews](../action_reviews.py) — Prepare, inspect and decide skill source deletions.
- [Routes](./routes.py) — Expose source discovery and map shared validation and save outcomes to HTTP responses.
- [GitHub App connection routes](./github_app_routes.py) — List safe metadata, create a verified connection, and replace its write-only key.
- [Models](./models.py) — Common source identity, typed GitHub responses, and revision-checked replacement requests.
- [Route policy](./route_policy.py) — Require administrator authentication and sanitize validation failures.
- [Sync routes](./sync_routes.py) — Inspect publication, preview a saved revision, and publish an explicitly selected candidate.
- [Sync models](./sync_models.py) — Sync command validation and safe error responses.
- [Grant routes](./grant_routes.py) — Read approved skill assignments and the group instance token.
- [Group grant PATCH](../mcp_permissions/grant_patch_routes.py) — Grant or revoke skill use through the shared administration endpoint.
- [Dependencies](./dependencies.py) — Compose request-scoped source management from the store and access checker, plus sync and grant services.
