---
type: Software Module
title: Skill Source Administration
description: REST configuration for externally authored skill sources.
---

# Files

- [Routes](./routes.py) — Discover supported types and create, list, read, and replace source configuration without importing content.
- [Models](./models.py) — Configuration responses and revision-checked replacement requests.
- [Route policy](./route_policy.py) — Require administrator authentication and sanitize validation failures.
- [Dependencies](./dependencies.py) — Build the request-scoped configuration store from shared persistence.
