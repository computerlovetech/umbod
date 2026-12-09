---
type: Software Module
title: "MCP elicitation"
description: "Shared binary human confirmation for MCP tool calls."
---

# Files

- [__init__.py](./__init__.py) — Public confirmation API and operation and outcome types.
- [protocol.py](./protocol.py) — Direct tool confirmation, modern input-required results and legacy client elicitation.
- [state.py](./state.py) — Short-lived continuation state bound to the operation, caller, client and typed command.
