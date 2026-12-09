---
type: Software Module
title: Skills
description: Transport-independent Agent Skills and their storage contracts.
---

# Files

- [Public API](./__init__.py) — Skill values and storage ports.
- [Models](./models.py) — Require DTO identity and description to match SKILL.md, and validate supporting file paths.
- [Frontmatter](./frontmatter.py) — Validate required SKILL.md frontmatter without rewriting the document or interpreting optional fields.
- [Ports](./ports.py) — Verify repository access, read one upstream revision, and stage or approve versioned import candidates.
- [Sources](./sources.py) — Git selectors, snapshot revisions, import previews, and typed failures.
- [Configuration](./configuration.py) — Typed source definitions, GitHub access references, and configuration revisions.
- [Schema](./schema.py) — Backend-neutral storage for source definitions and their revisions.
- [Configuration store](./store.py) — Persist revision-checked source settings and remove a deleted source’s pending and published snapshots atomically.
- [Sync](./sync.py) — Read one revision and compute a review diff without changing the last publication.
- [Snapshot schema](./snapshot_schema.py) — Store candidate and publication bytes independently from the source definition.
- [Snapshot store](./snapshot_store.py) — Replace the pending preview or publish its exact bytes after checking both source and publication versions.
