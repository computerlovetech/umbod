---
type: Software Module
title: Skill Source Administration
description: REST configuration and manual sync for externally authored skill sources.
---

# Files

- [Routes](./routes.py) — Discover supported types and create, list, read, and replace source configuration without importing content.
- [Models](./models.py) — Configuration responses and revision-checked replacement requests.
- [Route policy](./route_policy.py) — Require administrator authentication and sanitize validation failures.
- [Sync routes](./sync_routes.py) — Inspect publication, preview a saved revision, and publish an explicitly selected candidate.
- [Sync models](./sync_models.py) — Review and publication summaries without repository file contents.
- [Dependencies](./dependencies.py) — Compose request-scoped stores and a hardened GitHub client for preview requests.
