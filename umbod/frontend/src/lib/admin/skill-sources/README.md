---
type: Software Module
title: Skill source administration
description: GitHub skill-source configuration and manual snapshot sync.
---

# Files

- [Schemas](./domain/schemas.ts) — Strict GitHub writes, saved records and identity-only unsupported inventory entries.
- [Source discovery](./domain/source-types.ts) — Supported operations and compatibility with the GitHub configuration form.
- [Port](./port.ts) — Source discovery, reads, and writes consumed by the configuration editor.
- [HTTP adapter](./http-route.ts) — Admin REST routes for source discovery and revision-checked configuration.
- [Screen state](./skill-sources-state.svelte.ts) — Configuration drafts, repository checks, setup, and selection of the standalone snapshot review.
- [Editor errors](./skill-source-state-errors.ts) — Safe feedback for repository checks, validation, and uncertain save outcomes.
- [Sync port](./sync-port.ts) — Read the last publication, prepare a review, and publish its candidate.
- [Sync state](./skill-source-sync-state.svelte.ts) — Check status, stage commit-pinned previews, detect unchanged snapshots, and publish the approved candidate.
