---
type: Software Module
title: "Filesystem node presentation"
description: "Caller-specific node enrichment, response models and links."
---

# Files

- [__init__.py](./__init__.py) — Public node resource links and view URL exports.
- [enrichment.py](./enrichment.py) — Rechecks node revisions, parents and breadcrumbs, batches sharing details only for nodes with Share, and adds navigation links.
- [links.py](./links.py) — Configured authenticated browser view URLs and canonical current-file MCP resource links.
- [models.py](./models.py) — Node summaries, get-only download links and expiry, created directory inheritance, sharing metadata and child envelopes.
