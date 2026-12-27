---
type: Software Module
title: Shared connector setup fields
description: Editable nonsecret setup controls for hosts that own submission, credentials and navigation.
---

# Components

- [McpSetupFields](./McpSetupFields.svelte) — Named form inputs for server details and a lockable endpoint, with endpoint change notification.
- [SdkSetupTarget](./SdkSetupTarget.svelte) — Proposed and edited HTTP destination with a caller-owned slot for additional controls.
- [PublicationStep](./PublicationStep.svelte) — Separate publish and finish actions for a confirmed connector revision in the browser or MCP App.
- [Publication tests](./publication-step.dom.test.ts) — Busy, successful, rejected and unconfirmed publication states.
- [Theme](../../../../styles/theme.css) — Default control tokens for hosts without the workspace stylesheet.
- [Standalone tests](./fields.dom.test.ts) — Direct rendering, editing and credential isolation without a page or API.
