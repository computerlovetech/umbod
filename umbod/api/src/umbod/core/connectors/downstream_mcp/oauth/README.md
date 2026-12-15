---
type: Software Module
title: "Shared connector OAuth"
description: "Host-owned shared authorization coordination and injected session boundaries."
---

# Files

- [__init__.py](./__init__.py) — Package boundary.
- [ports.py](./ports.py) — Host, authorization-session and validated metadata discovery contracts.
- [service.py](./service.py) — Shared sign-in, callback, refresh and diagnostics coordination.
- [provider.py](./provider.py) — Public-client authorization policy and safe failure categories.

# Integration

- [Shared OAuth infrastructure](../../../../infrastructure/mcp_oauth/README.md) — Metadata discovery adapter and optional assembly for hosts that supply an OAuth service.
- [REST hosting](../../../../hosting/rest_service.py) — The Kubernetes API does not inject this process-local service. Do not use it to coordinate callbacks across workers.
- [Personal OAuth](../personal/oauth/README.md) — Browser sign-in in the hosted API uses durable attempts, including callback claims and PKCE verification.
