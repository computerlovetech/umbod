---
type: Software Module
title: Connector presentation
description: Reusable identity and configuration presentation without administration or dashboard dependencies.
---

# Presentation

- [Sidebar](ConnectorSidebarList.svelte) — Controlled rows for the administrator and dashboard workspaces.
- [Detail summary](ConnectorDetailSummary.svelte) — Selected connector identity and disclosure with caller-supplied status and actions.
- [Reference group](ConnectorReferenceGroup.svelte) — Named definition list for technical details.
- [Detail item](ConnectorDetailItem.svelte) — Individual name and value inside a reference group.
- [Connector icon](ConnectorIcon.svelte) — Decorative image with an initials fallback; callers provide the accessible name.
- [Initials](connector-icon.ts) — Shared fallback text for connector rows.
- [Setup fields](setup/README.md) — Nonsecret native, downstream MCP and portable HTTP inputs for host-owned forms.
- [Portable HTTP](portable/README.md) — Review, status and destination fields without workspace or API dependencies.
