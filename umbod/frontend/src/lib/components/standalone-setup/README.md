---
type: Software Module
title: Standalone administrator reviews
description: Standalone App and browser entry points for connector setup, personal OAuth, deletion reviews and provider group mapping resets.
---

# Files

- [Entry point](../../../standalone/main.ts) — MCP Apps handshake, app-only server calls, secure link opening and teardown.
- [Host view](../../../standalone/host-view.ts) — Routes validated handoffs to setup or trusted reviews and keeps decision state across remounts.
- [Review registrations](../../../standalone/reviews.ts) — Pairs strict App handoffs and exact browser paths with Svelte components and lazy, host-scoped state.
- [Browser entry](../../../standalone/browser/main.ts) — Mounts a top-level personal OAuth or deletion review after validating the browser route.
- [Browser routes](../../../standalone/browser/route.ts) — Checks review paths and identifiers and rejects query strings and fragments.
- [Personal OAuth review](../personal-oauth-review/README.md) — Administrator decisions and read-only recovery for personal connector creation and policy replacement.
- [Deletion review](../deletion-review/README.md) — Authenticated decisions on group, shared namespace, skill source, connector and portable HTTP binding deletion or provider group mapping reset.
- [Decision markers](./decision-markers.ts) — Web Locks and short-lived browser records guard uncertain decisions across tabs and remounts.
- [Document](../../../standalone/index.html) — Standalone build entry without workspace navigation or authentication.
- [Surface](../../../standalone/surface.css) — Compact light and dark host styling.
- [Setup host](./setup-host.ts) — Isolates portable actions from link-only native and shared MCP handoffs.
- [Setup session](./setup-session.svelte.ts) — Editable review, secure handoff, save confirmation and publication decisions.
- [Setup app](./SetupApp.svelte) — Review and publication controls without credential inputs.
- [Host tests](../../../standalone/host-view.dom.test.ts) — Handoff validation, origin checks, session replacement and uncertain decisions.
- [Build tests](../../../standalone/build.test.ts) — Self-contained MCP App and browser review documents without workspace dependencies.
- [Interaction tests](./setup-app.dom.test.ts) — Settings, handoff, cancellation, stale responses and explicit publication.
