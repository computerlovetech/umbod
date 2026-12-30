---
type: Software Module
title: "Filesystem content"
description: "Authorized uploads, streaming reads and direct-download delivery over independent content storage."
---

# Files

- [__init__.py](./__init__.py) — Public content operation exports.
- [ports.py](./ports.py) — Caller-aware upload, replacement, and download contract.
- [models.py](./models.py) — Download summary, byte stream and size.
- [delivery.py](./delivery.py) — Optional external download port with validated, immutable requests and private URL instructions.
- [grants.py](./grants.py) — Five-minute encrypted GET grants bound to the caller snapshot, file and revision.
- [service.py](./service.py) — Authorized streaming reads with optional revision checks, bounded uploads and revision-checked replacement.
- [errors.py](./errors.py) — Upload byte-limit failure.
