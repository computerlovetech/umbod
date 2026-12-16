---
type: Software Module
title: "Filesystem infrastructure"
description: "Filesystem composition and concrete content storage over the application's shared database."
---

# Files

- [content_settings.py](./content_settings.py) — Application-facing content backend declarations and location validation.
- [__init__.py](./__init__.py) — Package exports.
- [config.py](./config.py) — Content storage configuration.
- [factory.py](./factory.py) — Shared-database namespace registry, issuer-bound management, item sharing, homes, browsing and transfers.
- [inmemory.py](./inmemory.py) — Application-retained content storage with immutable publication and concurrent async reads/writes.
- [io.py](./io.py) — Cancellation-safe host I/O.
- [local_content.py](./local_content.py) — Concurrent local content storage through immutable object publication.
- [migration/](./migration/README.md) — Verified immutable local-to-S3 migration and dry-run planning.
- [objects.py](./objects.py) — Trusted content directory operations.
- [keys.py](./keys.py) — Canonical logical content key validation without host filesystem dependencies.
- [s3_validation.py](./s3_validation.py) — Shared S3 bucket, region, endpoint and prefix rules for application and adapter configuration.
- [s3_content.py](./s3_content.py) — Immutable S3 storage, default direct single-PUT upload capability and operation-scoped clients.
- [S3 infrastructure edge](./s3/README.md) — SDK protocols, response validation, provider configuration, and cancellation-safe resource cleanup.

# Related links

- [ADR-009](../../../../../project/architecture-records/ADR-009-transport-neutral-upload-sessions.md) — Upload publication remains separate from byte storage and transfer instructions.
- [ADR-006](../../../../../project/architecture-records/ADR-006-filesystem-infrastructure-boundary.md) — Shared-database namespace and policy storage, independently selected content storage.
- [Filesystem boundary detail](../../../../../project/architecture-records/supporting/filesystem-boundaries.md) — Trusted POSIX directory requirements and byte publication outside database transactions.
- [REST filesystem](../../rest/filesystem/README.md) — Request-scoped authorized content operations over an application-retained content adapter.
