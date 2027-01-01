---
type: Software Module
title: "Configuration"
description: "Operator settings, validation and conversion into runtime application configuration."
---

# Files

- [base.py](./base.py) — Shared configuration model and validation-error redaction.
- [__init__.py](./__init__.py) — Package exports.
- [app.py](./app.py) — Assembles runtime settings and requires PostgreSQL and S3-compatible file storage in cluster mode.
- [build.py](./build.py) — Operator-to-runtime assembly, purpose-specific download keys, S3 backend selection and local content directory normalization.
- [connector_encryption.py](./connector_encryption.py) — Shared API and MCP selection of ciphers for saved connector credentials.
- [connector_reads.py](./connector_reads.py) — Decodes the operator’s exact read approvals and rejects duplicate JSON fields.
- [defaults.py](./defaults.py) — Configuration defaults.
- [derive.py](./derive.py) — Configuration loading and durable storage checks for API and MCP startup.
- [group_membership.py](./group_membership.py) — Loads provider mapping rules and registered Umbod group IDs for caller resolution.
- [identity_policy.py](./identity_policy.py) — Issuer-bound identity registrations, Local simulation eligibility and filesystem managed-issuer selection.
- [inspection.py](./inspection.py) — Redacted inspection.
- [mcp_administrator.py](./mcp_administrator.py) — Administrator listener settings and reserved port validation.
- [operator.py](./operator.py) — Deployment storage (SQLite by default or PostgreSQL), validated preview byte limits, public collector URLs and fail-closed filesystem backend combinations.
- [personal_connection_policy.py](./personal_connection_policy.py) — Personal identity and OAuth policy resolution.
- [secret_derivation.py](./secret_derivation.py) — Secret derivation.
- [server_settings.py](./server_settings.py) — Server root-secret preflight and API-only workspace and public logout settings.
- [system_settings.py](./system_settings.py) — Deployment defaults for file deletion approval and Local SDK authoring.
- [validate.py](./validate.py) — Profile and authentication resolution, Local simulation token checks and cross-field validation.
