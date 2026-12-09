---
type: Software Module
title: Skill source administration
description: GitHub skill-source configuration and manual snapshot sync.
---

# Files

- [Schemas](./domain/schemas.ts) — Validated GitHub source definitions, saved records, and replacement commands.
- [Port](./port.ts) — Source discovery, reads, and writes consumed by the configuration editor.
- [HTTP adapter](./http-route.ts) — Admin REST routes for source discovery and revision-checked configuration.
- [Editor state](./skill-sources-state.svelte.ts) — Configuration drafts, live repository checks, and the Configure → Review skills → Publish wizard.
- [Editor errors](./skill-source-state-errors.ts) — Safe feedback for repository checks, validation, and uncertain save outcomes.
- [Sync port](./sync-port.ts) — Read the last publication, prepare a review, and publish its candidate.
- [Sync state](./skill-source-sync-state.svelte.ts) — Check status, stage commit-pinned previews, and publish only the approved candidate.
