---
type: Software Module
title: MCP Skills
description: Expose approved SkillSource snapshots through the MCP Skills extension.
---

# Files

- [Extension](./extension.py) — Bind managed Skills discovery to the active HTTP request, including direct FastMCP dispatch.
- [Provider](./provider.py) — Admit only the provider’s exact approved files and manifests for managed callers or verified humans with current direct and group grants.
- [Published skill reader](../../core/skills/publications.py) — Resolve exact use grants against approved snapshots.
