---
type: Software Module
title: Administrator agent client
description: Validated HTTP contracts for managing public MCP identities, memberships and credentials.
---

# Source

- [Schemas](./domain/schemas.ts) — Request and response contracts for memberships and credentials.
- [Port](./port.ts) — Shared operations used by Agents and Permissions.
- [HTTP routes](./http-route.ts) — Admin route adapter over the shared transport.
- [Route tests](./http-route.test.ts) — Wire validation, revision checks and lifecycle route coverage.
