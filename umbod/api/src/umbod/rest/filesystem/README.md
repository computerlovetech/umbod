---
type: Software Module
title: "Filesystem REST"
description: "Authenticated namespace filesystem browsing, item sharing, creation, transfers and permanent single-file removal."
---

# Files

- [__init__.py](./__init__.py) — Package exports.
- [app.py](./app.py) — Personal, administrator, and delegated transfer ASGI mounts under the existing API.
- [runtime.py](./runtime.py) — Shared persistence and content dependencies for the mounted filesystem apps.
- [access.py](./access.py) — Shared caller metadata dependency and enriched browse response schemas.
- [deps.py](./deps.py) — Request-local caller and service composition.
- [errors.py](./errors.py) — Safe domain error translation.
- [sharing.py](./sharing.py) — Recipient search, policy views and conditional writes for grants and directory inheritance.
- [deletion.py](./deletion.py) — Authorized permanent file DELETE requiring one strong quoted positive numeric If-Match revision.
- [metadata.py](./metadata.py) — Per-operation node OPTIONS and atomic revision-checked metadata, rename and move PATCH for files and directories.
- [download_transfers.py](./download_transfers.py) — Capability-only GET streams a revision-bound attachment after checking current access for the issuing caller.
- [downloads.py](./downloads.py) — Private temporary storage redirects and streamed attachments with deterministic source cleanup.
- [uploads.py](./uploads.py) — Authorized S3-direct or API-transfer begin, no-store session instructions and idempotent verified completion.
- [upload_transfers.py](./upload_transfers.py) — Capability-only PUT under /api/filesystem; request-local services and no-store success/error responses.
- [models.py](./models.py) — Strict upload requests, explicit transfer authorization and unavailable descriptors, metadata and child envelopes.
- [routes.py](./routes.py) — Caller namespace and incoming share listings, personal browse defaults, private homes and authorized node/content delivery.

# Related links


- [ADR-006](../../../../../project/architecture-records/ADR-006-filesystem-infrastructure-boundary.md) — Filesystem storage and ownership boundary.
- [ADR-009](../../../../../project/architecture-records/ADR-009-transport-neutral-upload-sessions.md) — Accepted upload contract; abandoned sessions and unreferenced bytes have no automatic cleanup guarantee.
