---
type: Software Module
title: Skills
description: Transport-independent Agent Skills, snapshot publication, and group grants.
---

# Files

- [Public API](./__init__.py) — Skill values, storage ports, and group grants.
- [Models](./models.py) — Require DTO identity and description to match SKILL.md, and validate supporting file paths.
- [Frontmatter](./frontmatter.py) — Validate required SKILL.md frontmatter without rewriting the document or interpreting optional fields.
- [Ports](./ports.py) — Verify repository access, read one upstream revision, and stage or approve versioned import candidates.
- [Deletion](./deletion.py) — Bind source deletion to the reviewed configuration, preview, publication and grants; recheck under the write lock.
- [Source types](./source_types.py) — Register source descriptors, access checks and grant selectors, and project the public discovery list.
- [Management](./management.py) — Validate source access and coordinate creation and revision-checked replacement before committing changes.
- [Setup](./setup.py) — Share setup reviews across administrators, validate final settings, and save the receipt and source atomically.
- [Setup schema](./setup_schema.py) — Instance-wide idempotency records, internal initiator and decision identities, and public review states.
- [Summaries](./summaries.py) — Shared source, publication and preview metadata without repository contents or credentials.
- [Sources](./sources.py) — Git selectors, snapshot revisions, import previews, and typed failures.
- [Configuration](./configuration.py) — Typed source definitions, GitHub access references, and configuration revisions.
- [Schema](./schema.py) — Backend-neutral storage for source definitions and their revisions.
- [Configuration store](./store.py) — Persist revision-checked settings and clear grants when a source changes its registered selector or is deleted.
- [GitHub App connections](./github_app_connections.py) — Repository bindings, protected key values, and connection outcomes.
- [GitHub App ports](./github_app_ports.py) — Manage connection metadata, read credentials, and verify an installation.
- [Private-key port](./github_app_private_key_port.py) — Read and write a connection’s private key by its opaque ID.
- [Connection schema](./github_app_schema.py) — Persist public connection metadata separately from its private key.
- [Connection store](./github_app_store.py) — Keep connection references stable across key rotation.
- [Sync](./sync.py) — Read one revision and compute a review diff without changing the last publication.
- [Snapshot schema](./snapshot_schema.py) — Store candidate and publication bytes independently from the source definition.
- [Snapshot store](./snapshot_store.py) — Stage previews and publish approved snapshots while pruning grants for removed skills.
- [Grant contract](./grants.py) — Published skill identities, the skill grant resource and action, and typed grant outcomes.
- [Published skill reader](./publications.py) — Read approved skills allowed by current group-instance grants in one persistence snapshot.
- [Grant reader](./grant_reader.py) — Adapt existing skill assignments to the shared group grant read port in the caller's session.
- [Grant store](./grant_store.py) — Grant, revoke, and list published skill access for registered group instances.
- [Grant catalogue contract](./grant_catalogue.py) — Published skill metadata and group-specific assignment flags and registration identity.
- [Grant catalogue reader](./grant_catalogue_store.py) — Read approved metadata with or without a group and its grants in one snapshot, without upstream access.
- [Grant schema](./grant_schema.py) — Backend-neutral storage for explicit group-to-skill grants.
- [Grant cleanup](./grant_cleanup.py) — Remove obsolete grants in the source or publication transaction.
- [Grant usage](./grant_usage.py) — Prevent deletion of a group instance with active skill grants.
