---
type: Software Module
title: "Authorized filesystem browsing"
description: "Discoverable node summaries, filtered child listing and visible ancestry."
---

# Files

- [__init__.py](./__init__.py) — Public module exports.
- [exploration/](./exploration/README.md) — Transport-neutral inspection, sorted listing and bounded tree composition.
- [ancestry.py](./ancestry.py) — Shared contiguous discoverable breadcrumbs and hierarchy validation.
- [models.py](./models.py) — Safe node summaries and minimal nonempty breadcrumb paths.
- [ports.py](./ports.py) — Browsing contract.
- [service.py](./service.py) — Filters managed children by batched authority including ownership, redacts hidden parents and initializes a missing structural root under serialization.
