---
type: Software Module
title: "MCP elicitation"
description: "Shared binary human confirmation for MCP tool calls."
---

# Files

- [__init__.py](./__init__.py) — Public confirmation API and operation and outcome types.
- [protocol.py](./protocol.py) — Modern challenge verification and answer classification, single-use filesystem confirmation and legacy backchannel prompts.
- [state.py](./state.py) — Short-lived continuation state bound to the operation, caller context or fingerprint, client and typed command.
