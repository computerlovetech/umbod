---
type: Software Module
title: "S3 infrastructure edge"
description: "SDK-specific client, response, and cancellation boundaries for immutable S3 byte storage."
---

# Files

- [__init__.py](./__init__.py) — Internal package boundary without concrete driver exports.
- [composition.py](./composition.py) — Per-provider signal wiring and structured logging receiver for S3 failures.
- [diagnostics.py](./diagnostics.py) — Operation spans, expected upload verification misses and immutable failure evidence with allowlisted AWS codes and statuses.
- [observed.py](./observed.py) — SDK client and response body decorators that observe failures before cleanup.
- [edge.py](./edge.py) — Client provider protocol, validated SDK responses, lazy default credential chain, and bounded SDK retries.
- [uploads.py](./uploads.py) — Conditional exact-length presigning, signed-header guards and bounded SHA256 readback with sanitized SDK failures.
- [downloads.py](./downloads.py) — Short-lived GET signing with safe attachment overrides and validated external URLs.
- [lifecycle.py](./lifecycle.py) — Settled SDK operations and operation-scoped clients under repeated cancellation.

# Related links

- [S3 content driver](../s3_content.py) — Bounded streaming byte storage and immutable multipart publication.
- [Content configuration](../config.py) — Required bucket, region, endpoint, canonical prefix, and addressing-style validation.
