---
type: Software Module
title: Connectors
description: Public connector authoring contracts, capability metadata and manifest validation.
---

# Files

- [__init__.py](./__init__.py) — Public connector exports.
- [capability_description.py](./capability_description.py) — Capability descriptions.
- [declaration.py](./declaration.py) — Shared Connector class, per-instance check and capability declarations, and v2/v3 manifest export for CPython and Monty.
- [http.py](./http.py) — SDK async request context for connector handlers.
- [models.py](./models.py) — Host-side Pydantic configuration check result fields.
- [sandbox.py](./sandbox.py) — Builds the restricted SDK package tree for read-only Monty mounts.
- [_mount.py](./_mount.py) — Maps Monty connector module filenames to SDK source files.
- [_check_result.py](./_check_result.py) — Mounted configuration check factories and guest result export.
- [_tool_result.py](./_tool_result.py) — SDK tool failure codes and tagged export of handler results.
- [_projection.py](./_projection.py) — CPython signature normalization, manifest export and handler validation.
- [_sandbox_projection.py](./_sandbox_projection.py) — Monty projection of declarations for host verification.
- [types.py](./types.py) — Typed declaration options and HTTP target contracts.
- [uploaded_file.py](./uploaded_file.py) — File input contract.
- [manifest.py](./api/manifest.py) — Host-side validation of SDK manifests and handler signatures.
- [handler_contract.py](./api/handler_contract.py) — Resolves public tool names, inferred inputs, descriptions and defaults from signature facts.
- [schema_policy.py](./api/schema_policy.py) — Bounds structural schemas and local references for ordinary tool inputs.
- [_closed_schema.py](./api/_closed_schema.py) — Closed object schemas and valid public parameter names.
- [_manifest_wire.py](./api/_manifest_wire.py) — Version-specific manifest fields, capability records, upload schemas and connection test restrictions.
- [resource_uris.py](./api/resource_uris.py) — Resource template validation, overlap detection and URI argument extraction.
- [settings.py](./api/settings.py) — Closed scalar schemas and strict settings validation for both managed manifest versions.
- [Target declarations](./api/targets.py) — Kind-qualified target identities and host-side validation of registered manifest fields.
- [HTTP targets](./api/http_targets.py) — Shared HTTP declarations and target validation rules.
- [HTTP request boundary](./api/http.py) — Validates relative requests, builds JSON, form, binary and multipart bodies and checks upstream responses.
- [Binary transfers](./api/http_binary.py) — Media type checks and bounded Base64 decoding.
- [Multipart uploads](./api/http_multipart.py) — File field validation and multipart body assembly.
- [HTTP errors](./api/http_errors.py) — Shared validation error for the HTTP boundary.
- [HTTP operations](./api/http_operations.py) — Validates named contracts, resolves calls and projects response fields.
- [HTTP headers](./api/http_headers.py) — Validates request headers and administrator token mappings, and projects allowlisted response headers.
- [HTTP paths](./api/http_path.py) — Shared path segment validation for declarations and requests.
- [HTTP invocation scope](./api/http_scope.py) — Owns and cancels asynchronous host requests for one invocation.

# Related guidance

- [Packaged source](../skills/draft-agent-connector/references/packaged-source.md) — Distribution metadata and declared source files for operator delivery.

- [SDK HTTP](../skills/draft-agent-connector/references/sdk-http.md) — Named operation contracts, bounded transfers, credentials and response handling.
- [Offline testing](../skills/draft-agent-connector/references/sdk-testing.md) — Fake transport assertions and CPython/Monty parity.
- [Connector authoring skill](../skills/draft-agent-connector/SKILL.md) — Authoring workflow and contract reference.
