---
type: Software Module
title: "Filesystem administration"
description: "Shared namespace administration ports, schemas and validated HTTP adapters."
---

# Files

- [domain/namespaces.ts](./domain/namespaces.ts) — Full namespace views with group grants and metadata-only write schemas.
- [namespaces-port.ts](./namespaces-port.ts) — Shared namespace administration port, separate from content access and deletion reviews.
- [namespaces-route.ts](./namespaces-route.ts) — List shared namespaces, create without grants and edit metadata against current revisions.
- [namespaces-route.test.ts](./namespaces-route.test.ts) — Transport-port request contracts and invalid authority-bearing input tests.
