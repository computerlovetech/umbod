---
type: Software Module
title: Agent tokens
description: Administrator-managed credentials for named agents with exact group memberships and a public MCP audience.
---

# Files

- [__init__.py](./__init__.py) — Public agent token contracts and service exports.
- [errors.py](./errors.py) — Management conflicts and opaque verification failures.
- [factory.py](./factory.py) — Independent management and verification composition over the shared database.
- [generation.py](./generation.py) — Secure token entropy and identifiers.
- [directory.py](./directory.py) — Project live agent IDs and labels without credential digests and read membership bindings for selected agents.
- [models.py](./models.py) — Agent identity, versioned memberships, credential metadata, and issuance results.
- [ports.py](./ports.py) — Dependencies for group lookup, time, and credential storage.
- [service.py](./service.py) — Administrator lifecycle operations and public MCP verification against every bound group instance.
- [schema.py](./schema.py) — Backend-neutral persistence schema for agent credentials and their group bindings.
- [store.py](./store.py) — Credential writes with group-instance checks and atomic grant cleanup when an agent is removed.
