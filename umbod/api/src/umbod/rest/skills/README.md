---
type: Software Module
title: Skill Source Administration
description: REST configuration and manual sync for externally authored skill sources.
---

# Files

- [Routes](./routes.py) — Discover and manage sources, verify repository access on validation and saves, and delete a saved revision without contacting GitHub.
- [Models](./models.py) — Configuration responses and revision-checked replacement requests.
- [Route policy](./route_policy.py) — Require administrator authentication and sanitize validation failures.
- [Sync routes](./sync_routes.py) — Inspect publication, preview a saved revision, and publish an explicitly selected candidate.
- [Sync models](./sync_models.py) — Review and publication summaries without repository file contents.
- [Dependencies](./dependencies.py) — Compose request-scoped stores and hardened GitHub access-check and preview dependencies.
