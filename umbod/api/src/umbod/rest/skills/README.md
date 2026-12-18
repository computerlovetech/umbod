---
type: Software Module
title: Skill Source Administration
description: REST source configuration, manual sync, and exact group skill assignments.
---

# Files

- [Routes](./routes.py) — Discover and manage sources, verify repository access on validation and saves, and delete a saved revision without contacting GitHub.
- [GitHub App connection routes](./github_app_routes.py) — List safe metadata, create a verified connection, and replace its write-only key.
- [Source types](./source_types.py) — Supported operations and the inline GitHub configuration schema for administrator discovery.
- [Models](./models.py) — Common source identity, typed GitHub responses, and revision-checked replacement requests.
- [Route policy](./route_policy.py) — Require administrator authentication and sanitize validation failures.
- [Sync routes](./sync_routes.py) — Inspect publication, preview a saved revision, and publish an explicitly selected candidate.
- [Sync models](./sync_models.py) — Review and publication summaries without repository file contents.
- [Grant routes](./grant_routes.py) — Read approved skill assignments and the group instance token.
- [Group grant PATCH](../mcp_permissions/grant_patch_routes.py) — Grant or revoke skill use through the shared administration endpoint.
- [Dependencies](./dependencies.py) — Compose request-scoped source, sync, and grant services.
