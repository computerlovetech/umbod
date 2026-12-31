---
type: Software Module
title: "Filesystem deletion"
description: "Human approval and revision-checked file deletion."
---

# Files

- [__init__.py](./__init__.py) — Public deletion tool, approval and command exports.
- [tool.py](./tool.py) — Human-approved, revision-checked removal of one file and its policies, never directories or stored bytes.
- [approval.py](./approval.py) — Deletion-specific confirmation prompt and direct-call approval policy.
- [approval_state.py](./approval_state.py) — Binds confirmation to a user or managed issuance, client and exact deletion command.
- [Shared MCP elicitation](../../elicitation/README.md) — Modern continuations and legacy human confirmation.
- [models.py](./models.py) — Deletion command, human confirmation and result contracts.
- [ports.py](./ports.py) — Deletion confirmation and instance policy contracts.
