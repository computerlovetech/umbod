---
type: Software Module
title: Skill source administration
description: GitHub skill-source configuration and manual snapshot sync.
---

# Files

- [Schemas](./domain/schemas.ts) — Validated GitHub source definitions, saved records, and replacement commands.
- [Port](./port.ts) — Source discovery, reads, and writes consumed by the configuration editor.
- [HTTP adapter](./http-route.ts) — Admin REST routes for source discovery and revision-checked configuration.
- [Editor state](./skill-sources-state.svelte.ts) — Drafts, live repository checks, legacy access repair, and revision-checked saves.
- [Editor errors](./skill-source-state-errors.ts) — Safe feedback for repository checks, validation, and uncertain save outcomes.
- [Sync port](./sync-port.ts) — Read the last publication, prepare a review, and publish its candidate.
- [Sync state](./skill-source-sync-state.svelte.ts) — Review and approve commit-pinned previews independently of configuration drafts.
