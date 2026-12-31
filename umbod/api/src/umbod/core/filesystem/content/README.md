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
- [grants.py](./grants.py) — Five-minute encrypted GET grants bound to the file, revision and either a human snapshot or a managed credential issuance.
- [operations.py](./operations.py) — Transaction-bound parent access and file publication with caller ownership.
- [service.py](./service.py) — Authorized revision-bound streams, current read checks, bounded uploads and revision-checked replacement.
- [errors.py](./errors.py) — Upload byte-limit failure.
