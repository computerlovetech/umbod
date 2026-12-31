---
type: Software Module
title: "Filesystem REST"
description: "Authenticated namespace filesystem browsing, item sharing, creation, transfers and permanent single-file removal."
---

# Files

- [__init__.py](./__init__.py) — Package exports.
- [app.py](./app.py) — Personal, administrator and capability-only mounts with one application registry for sharing and transfers.
- [runtime.py](./runtime.py) — Shared persistence and content dependencies for the mounted filesystem apps.
- [access.py](./access.py) — Shared caller metadata dependency and enriched browse response schemas.
- [deps.py](./deps.py) — Request-local services and transfer authority from the configured issuer and registry.
- [errors.py](./errors.py) — Safe domain error translation.
- [sharing.py](./sharing.py) — Group, user and managed recipient search, policy views and conditional writes for grants and directory inheritance.
- [deletion.py](./deletion.py) — Authorized permanent file DELETE requiring one strong quoted positive numeric If-Match revision.
- [metadata.py](./metadata.py) — Per-operation node OPTIONS and atomic revision-checked metadata, rename and move PATCH for files and directories.
- [download_transfers.py](./download_transfers.py) — Capability GET checks access and revision before delivery and between bounded chunks, including for external storage.
- [downloads.py](./downloads.py) — Private temporary storage redirects and streamed attachments with deterministic source cleanup.
- [uploads.py](./uploads.py) — Authorized S3-direct or API-transfer begin, no-store session instructions and idempotent verified completion.
- [upload_transfers.py](./upload_transfers.py) — Capability PUT uses request-local transfer authority for staging and receipt, with no-store success and error responses.
- [models.py](./models.py) — Strict upload requests, explicit transfer authorization and unavailable descriptors, metadata and child envelopes.
- [routes.py](./routes.py) — Caller namespace and incoming share listings, personal browse defaults, private homes and authorized node/content delivery.

# Related links


- [ADR-006](../../../../../project/architecture-records/ADR-006-filesystem-infrastructure-boundary.md) — Filesystem storage and ownership boundary.
- [ADR-009](../../../../../project/architecture-records/ADR-009-transport-neutral-upload-sessions.md) — Accepted upload contract; abandoned sessions and unreferenced bytes have no automatic cleanup guarantee.
