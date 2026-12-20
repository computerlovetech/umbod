---
type: Software Module
title: Administrator system settings
description: Typed administration of instance-wide settings and their sources.
---

# Files

- [routes.py](./routes.py) — Registers static provider routes before namespace discovery, reads and conditional writes.
- [exposure.py](./exposure.py) — Lists configurable internal providers and reads or updates their revisioned exposure policies.
- [models.py](./models.py) — Typed namespace responses, discriminated setting operations and error contracts.
- [provider_group_mappings.py](./provider_group_mappings.py) — Revision-guarded set, edit and reset operations with indexed validation errors.
- [dependencies.py](./dependencies.py) — Trusted administrator access and request-scoped service composition.
- [System settings defaults](../../config/system_settings.py) — Read-only defaults from the startup configuration.
- [route_policy.py](./route_policy.py) — Section error handling and cache policy.
