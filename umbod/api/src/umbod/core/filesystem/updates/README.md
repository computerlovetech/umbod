---
type: Software Module
title: Filesystem node updates
description: Authorized revision-checked name, placement and metadata changes for files and directories.
---

# Files

- [__init__.py](./__init__.py) — Public node changes, patches, service and protocol exports.
- [models.py](./models.py) — Shared strict REST and MCP changes with explicit omitted-field preservation.
- [ports.py](./ports.py) — Caller-aware eligibility and node update contract.
- [placement.py](./placement.py) — Recursive ACL comparison for every principal and batched checks for writable descendants in the same zone.
- [service.py](./service.py) — Revision-checked edits, parent authorization for renames, same-zone moves and metadata-only updates on namespace roots.
