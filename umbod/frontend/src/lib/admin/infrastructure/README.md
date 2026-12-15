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
- [transport.ts](./transport.ts) — Authenticated JSON, multipart and raw-File transport with validated headers. Private setup requests use the workspace’s same-origin `/api` proxy.
- [transport.spec.ts](./transport.spec.ts) — Transport tests.
