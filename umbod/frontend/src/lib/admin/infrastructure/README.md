---
type: Software Module
title: "Administration infrastructure"
description: "Browser transport, public runtime configuration and administration API composition."
---

# Files

- [admin-api.ts](./admin-api.ts) — Composite administration client; authenticated workspace profiles live in the neutral workspace module.
- [browser-request.ts](./browser-request.ts) — Client failure presentation.
- [logout.ts](./logout.ts) — Logout navigation port and adapters.
- [logout.test.ts](./logout.test.ts) — Logout navigation tests.
- [public-configuration.ts](./public-configuration.ts) — Validated public runtime configuration, including shared filesystem preview limits.
- [public-configuration.test.ts](./public-configuration.test.ts) — Configuration validation tests.
- [schema.ts](./schema.ts) — Shared validation helpers.
- [connector-proposal-path.ts](./connector-proposal-path.ts) — Shared proposal review, approval and cancellation paths.
- [transport.ts](./transport.ts) — Workspace transport factory with the public configuration provider.
- [http-transport.ts](./http-transport.ts) — JSON and file requests, validated headers and private same-origin setup transport usable without the workspace.
- [transport.spec.ts](./transport.spec.ts) — Transport tests.
