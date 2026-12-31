---
type: Software Module
title: "Filesystem uploads"
description: "One-shot uploads and upload session adapters."
---

# Files

- [__init__.py](./__init__.py) — Public upload tools and command exports.
- [one_shot.py](./one_shot.py) — Bounded inline uploads with verified publication and no external transfer instructions.
- [one_shot_models.py](./one_shot_models.py) — One-shot upload arguments combining destination, metadata and inline content.
- [sessions.py](./sessions.py) — Presigned S3 or delegated API instructions for either caller, durable progress markers and verified completion with native file links.
- [session_models.py](./session_models.py) — Begin/complete inputs, sensitive single-PUT instructions and verified publication receipts.
