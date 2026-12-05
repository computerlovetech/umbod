---
type: Software Module
title: "Configuration"
description: "Operator settings, validation and conversion into runtime application configuration."
---

# Files

- [base.py](./base.py) — Shared configuration model and validation-error redaction.
- [__init__.py](./__init__.py) — Package exports.
- [app.py](./app.py) — Assembles module-owned runtime settings and coordinates cross-feature validation.
- [build.py](./build.py) — Operator-to-runtime assembly, S3 backend selection, local content directory normalization; no content storage when the filesystem is off.
- [defaults.py](./defaults.py) — Configuration defaults.
- [derive.py](./derive.py) — Configuration loading.
- [group_membership.py](./group_membership.py) — Loads provider mapping rules and registered Umbod group IDs for caller resolution.
- [identity_policy.py](./identity_policy.py) — Shared local identity eligibility and filesystem managed-issuer selection.
- [inspection.py](./inspection.py) — Redacted inspection, including whether the filesystem is enabled.
- [operator.py](./operator.py) — Operator settings, preview limits, collector URLs, the filesystem switch and fail-closed content backends, ignored when it is off.
- [personal_connection_policy.py](./personal_connection_policy.py) — Personal identity and OAuth policy resolution.
- [secret_derivation.py](./secret_derivation.py) — Secret derivation.
- [server_settings.py](./server_settings.py) — Server root-secret preflight.
- [system_settings.py](./system_settings.py) — Deployment default for the MCP file deletion approval setting.
- [validate.py](./validate.py) — Cross-field validation.
- [telemetry.py](./telemetry.py) — Collector-only settings and security validation independent of REST and MCP configuration.
