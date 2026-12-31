---
type: Software Module
title: "Filesystem exploration"
description: "Transport-neutral inspection, directory listing and bounded tree composition over authorized browsing."
---

# Files

- [__init__.py](./__init__.py) — Public exploration contracts and composition.
- [models.py](./models.py) — Strict targets, required limits and safe summary-only results.
- [ports.py](./ports.py) — Caller-supplied exploration operations without transport dependencies.
- [service.py](./service.py) — Inspection, bounded listings and depth-first traversal over one authorized view per managed operation.
- [scoped.py](./scoped.py) — Redacts structural parents and checks parent authority for rename and move in scoped browser results.

# Related links

- [Browsing](../README.md) — Permission-filtered low-level operations; independently shared nodes retain partial breadcrumbs.
