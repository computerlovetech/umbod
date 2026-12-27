---
type: Software Module
title: Connector source contracts
description: Shared rules for source directories, files and distribution compatibility.
---

# Files

- [descriptor.py](./descriptor.py) — Parses versioned source descriptors and checks directory and file identities.
- [assets.py](./assets.py) — Validates filenames, helper reservations and complete UTF-8 bundles.
- [_svg.py](./_svg.py) — Restricts the optional connector icon to bounded, inert SVG.
- [project.py](./project.py) — Checks static project metadata and plans Hatchling wheel inclusion.
- [compatibility.py](./compatibility.py) — Checks the single supported runtime dependency against a selected SDK version.
