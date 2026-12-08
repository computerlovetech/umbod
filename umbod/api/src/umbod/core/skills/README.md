---
type: Software Module
title: Skills
description: Transport-independent Agent Skills and their storage contracts.
---

# Files

- [Public API](./__init__.py) — Skill values and storage ports.
- [Models](./models.py) — Require DTO identity and description to match SKILL.md, and validate supporting file paths.
- [Frontmatter](./frontmatter.py) — Validate required SKILL.md frontmatter without rewriting the document or interpreting optional fields.
- [Ports](./ports.py) — Read one upstream revision, stage a candidate against current versions, and atomically approve by candidate ID.
- [Sources](./sources.py) — Git selectors, snapshot revisions, import previews, and typed failures.
- [Configuration](./configuration.py) — Typed source definitions, GitHub access references, and configuration revisions.
- [Schema](./schema.py) — Backend-neutral storage for source definitions and their revisions.
- [Configuration store](./store.py) — Persist source settings and reject stale edits without importing skill content.
- [Sync](./sync.py) — Prepare a diff without publishing, then approve the stored candidate without rereading the upstream source.

# Store guarantees

- [Configure](./ports.py#L28) — A changed source atomically advances its configuration version and invalidates only its candidates; its live snapshot stays in place.
- [Read state](./ports.py#L32) — Read the source configuration, its version, the publication version, and the published snapshot together as one consistent state.
- [Stage](./ports.py#L34) — Atomically compare both versions and store the immutable candidate under a fresh ID only if both still match.
- [Approve](./ports.py#L38) — In one transaction, recheck both versions, publish the stored snapshot and its revision, and invalidate that source’s candidates.
