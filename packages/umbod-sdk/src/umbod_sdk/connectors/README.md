---
type: Software Module
title: Connectors
description: Public connector authoring contracts, capability metadata and plugin discovery.
---

# Files

- [__init__.py](./__init__.py) — Public connector exports.
- [capability_description.py](./capability_description.py) — Capability descriptions.
- [declaration.py](./declaration.py) — Shared CPython and Monty authoring registry, connector declarations and version 2 target field export.
- [discovery.py](./discovery.py) — Connector package discovery.
- [http.py](./http.py) — Portable async request context for connector handlers.
- [models.py](./models.py) — Native Pydantic configuration check result fields.
- [sandbox.py](./sandbox.py) — Builds the restricted SDK package tree for read-only Monty mounts.
- [_mount.py](./_mount.py) — Maps Monty connector module filenames to SDK source files.
- [_portable_check_result.py](./_portable_check_result.py) — Mounted configuration check factories and guest result export.
- [_portable_tool_result.py](./_portable_tool_result.py) — Portable tool failure codes and tagged export of handler results.
- [output_schema.py](./output_schema.py) — Output schema definitions.
- [plugin_api.py](./plugin_api.py) — Public connector authoring API.
- [proxies.py](./proxies.py) — Model serialization and schema contracts.
- [types.py](./types.py) — Plugin registration and operation contracts.
- [uploaded_file.py](./uploaded_file.py) — File input contract.
- [api](./api/) — Connector definitions, parameters and registration.
- [manifest.py](./api/manifest.py) — Host-side validation of explicit schemas and portable manifests.
- [Target declarations](./api/targets.py) — Kind-qualified target identities and host-side validation of registered manifest fields.
- [HTTP targets](./api/http_targets.py) — Shared HTTP declaration type and version 2 validation rules.
- [HTTP request boundary](./api/http.py) — Validates relative requests, builds JSON, form, binary and multipart bodies and checks upstream responses.
- [Binary transfers](./api/http_binary.py) — Media type checks and bounded Base64 decoding.
- [Multipart uploads](./api/http_multipart.py) — File field validation and multipart body assembly.
- [HTTP errors](./api/http_errors.py) — Shared validation error for the HTTP boundary.
- [HTTP operations](./api/http_operations.py) — Validates named contracts, resolves calls and projects response fields.
- [HTTP headers](./api/http_headers.py) — Validates request headers and administrator token mappings, and projects allowlisted response headers.
- [HTTP paths](./api/http_path.py) — Shared path segment validation for declarations and requests.
- [HTTP invocation scope](./api/http_scope.py) — Owns and cancels asynchronous host requests for one invocation.

# Related guidance

- [Portable HTTP](../skills/draft-agent-connector/references/portable-http.md) — Named operation contracts, bounded transfers, credentials and response handling.
- [Offline testing](../skills/draft-agent-connector/references/portable-testing.md) — Fake transport assertions and CPython/Monty parity.
- [Connector authoring skill](../skills/draft-agent-connector/SKILL.md) — Authoring workflow and contract reference.
