---
type: Software Module
title: Standalone connector setup
description: Sandboxed MCP App for portable connector review and deliberate publication.
---

# Files

- [Entry point](../../../standalone/main.ts) — MCP Apps handshake, app-only server calls, secure link opening and teardown.
- [Document](../../../standalone/index.html) — Standalone build entry without workspace navigation or authentication.
- [Surface](../../../standalone/surface.css) — Compact light and dark host styling.
- [Setup host](./setup-host.ts) — Validated handoff, typed settings and revision-bound action contracts.
- [Setup session](./setup-session.svelte.ts) — Editable review, secure handoff, save confirmation and publication decisions.
- [Setup app](./SetupApp.svelte) — Review and publication controls without credential inputs.
- [Interaction tests](./setup-app.dom.test.ts) — Settings, handoff, cancellation, stale responses and explicit publication.
