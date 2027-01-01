---
type: Software Module
title: "MCP filesystem"
description: "MCP adapters for namespace-aware browsing, content, updates, file deletion and individual file/folder sharing."
---

# Modules

- [Filesystem browsing](./browsing/README.md) — Namespace and shared item discovery, bounded browse operations and readable results.
- [Filesystem deletion](./deletion/README.md) — Human approval and revision-checked file deletion.
- [Filesystem sharing](./sharing/README.md) — Individual item sharing and recipient discovery.
- [Filesystem node presentation](./nodes/README.md) — Caller-specific node enrichment, response models and links.
- [Filesystem uploads](./uploads/README.md) — One-shot uploads and upload session adapters.
- [Filesystem discovery](./discovery/README.md) — Instance-wide MCP availability and verified caller eligibility.

# Files

- [__init__.py](./__init__.py) — Public filesystem MCP composition and registration interfaces.
- [application.py](./application.py) — Bind the application registry to sharing and the identity resolver used for visibility, operations and event delivery.
- [registration.py](./registration.py) — One set of thirteen tools, directory inheritance, native file links and authorized download capabilities.
- [factory.py](./factory.py) — Operation-local service composition for filesystem tools and resources.
- [ports.py](./ports.py) — Caller capture, download issuance and operation-local service factory contracts.
- [caller.py](./caller.py) — Captures verified callers, maps Local OAuth sessions to REST identities and checks foreground credentials.
- [claim_fields.py](./claim_fields.py) — Permission claim sources.
- [argument_errors.py](./argument_errors.py) — Bounded field-level argument guidance derived from declared schemas, without submitted values or dynamic keys.
- [errors.py](./errors.py) — Safe public failures with recovery guidance and authorization-denial classification, without hidden-node disclosure.
- [resources.py](./resources.py) — Canonical bounded file reads with template provenance and access and revision checks after buffering.
- [inline_content.py](./inline_content.py) — Bounded UTF-8 and base64 payloads for inline uploads and replacements.
- [replace_content.py](./replace_content.py) — Replace an existing file’s content using its expected revision.
- [update.py](./update.py) — Revision-checked moves within namespaces, preserving item grants and inherited access.

# Related links

- [ADR-012: Permission-aware MCP tool visibility](../../../../../project/architecture-records/ADR-012-permission-aware-mcp-tool-visibility.md) — Caller-specific tool visibility and independent invocation authorization.
- [ADR-015: Self-describing built-in MCP tool contracts](../../../../../project/architecture-records/ADR-015-self-describing-built-in-mcp-tool-contracts.md) — Filesystem tool input schemas and operation descriptions.
- [ADR-006](../../../../../project/architecture-records/ADR-006-filesystem-infrastructure-boundary.md) — Filesystem ownership and storage boundary.
- [Shared namespace administration](../../rest/filesystem_administration/README.md) — Administrator-managed shared namespaces and registered group read or read/write access.
- [Filesystem HTTP boundary](../../rest/filesystem/README.md) — REST session transfers and downloads remain separate from the one-shot MCP upload contract.
- [ADR-009](../../../../../project/architecture-records/ADR-009-transport-neutral-upload-sessions.md) — Shared upload lifecycle and one-shot MCP boundary.
