---
type: Software Module
title: MCP logging
description: Sanitized MCP protocol, transport, invocation and audit observations.
---

# Files

- [__init__.py](./__init__.py) — Public audit and invocation logging interfaces.
- [audit/](./audit/) — Audit actors, outcomes, correlation and recording.
- [audit/identity.py](./audit/identity.py) — Record verified recipient kind and ID separately from human identity and optional legacy client attribution.
- [audit/discovery.py](./audit/discovery.py) — Sanitized client initialization and discovery facts and their debugging receiver.
- [auth.py](./auth.py) — Safe OAuth events from FastMCP authentication messages.
- [disconnect.py](./disconnect.py) — Interrupted MCP POST bodies and warning correlation without payloads or raw identifiers.
- [invocation/](./invocation/) — Formatting and output for MCP tool invocations.
- [protocol.py](./protocol.py) — Protocol completion signals with the resolved client family, Events adapter, selection source and bounded result or failure details.
- [sdk.py](./sdk.py) — Structured SDK transport and session records without session IDs.
