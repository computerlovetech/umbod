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
- [Source strategies](./source-strategy.ts) — Register typed draft and definition mappings by source type, rejecting duplicate registrations.
- [Editor model](./skill-source-state-model.ts) — Production strategy registration and shared editor feedback types.
- [GitHub editor](./github-source-strategy.ts) — GitHub draft defaults, configuration mapping, access choices, and repository connection rules.
- [Screen state](./skill-sources-state.svelte.ts) — Configuration drafts, repository checks, setup, selection for snapshot and deletion reviews, and inventory refresh.
- [Editor errors](./skill-source-state-errors.ts) — Safe feedback for repository checks, validation, and uncertain save outcomes.
- [Setup schemas](./domain/setup-schemas.ts) — Strict proposals, confirmation commands and terminal responses for skill source review.
- [Setup port](./setup-port.ts) — Read, approve or cancel a shared administrative setup.
- [Setup adapter](./setup-route.ts) — Same-origin requests bound to a single setup ID.
- [Review state](./setup-review-state.svelte.ts) — Edit a proposed source, enforce expiry and reconcile uncertain writes without replay.
- [Review page](../../components/admin/skill-sources/SkillSetupPage.svelte) — Register source editors and selector warnings for the administrator review.
- [Sync port](./sync-port.ts) — Read the last publication, prepare a review, and publish its candidate.
- [Sync state](./skill-source-sync-state.svelte.ts) — Check status, stage commit-pinned previews, detect unchanged snapshots, and publish the approved candidate.
