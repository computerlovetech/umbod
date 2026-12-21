---
type: Software Module
title: Standalone connector review
description: Shared MCP App for connector setup, portable publication and authenticated deletion review.
---

# Files

- [Entry point](../../../standalone/main.ts) — MCP Apps handshake, app-only server calls, secure link opening and teardown.
- [Host view](../../../standalone/host-view.ts) — Routes validated handoffs to setup or trusted deletion review and clears replaced sessions.
- [Deletion review](../deletion-review/DeletionReview.svelte) — Displays the target and consequences and collects an explicit decision.
- [Document](../../../standalone/index.html) — Standalone build entry without workspace navigation or authentication.
- [Surface](../../../standalone/surface.css) — Compact light and dark host styling.
- [Setup host](./setup-host.ts) — Validated handoff, typed settings and revision-bound action contracts.
- [Setup session](./setup-session.svelte.ts) — Editable review, secure handoff, save confirmation and publication decisions.
- [Setup app](./SetupApp.svelte) — Review and publication controls without credential inputs.
- [Host tests](../../../standalone/host-view.dom.test.ts) — Handoff validation, origin checks, session replacement and uncertain decisions.
- [Build tests](../../../standalone/build.test.ts) — Self-contained MCP App and browser review documents without workspace dependencies.
- [Interaction tests](./setup-app.dom.test.ts) — Settings, handoff, cancellation, stale responses and explicit publication.
