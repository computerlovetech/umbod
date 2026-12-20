---
type: Software Module
title: Dashboard agent behaviour
description: Role-specific presentation of agent-submitted reports.
---

# Files

- [Dashboard reports](DashboardReports.svelte) — Verified workspace identity, revalidation and report session lifetime.
- [Report session](ReportSession.svelte) — Selects personal or administrator reports and returns to the list after deletion.
- [Personal reports](../personal/agent-behaviour/PersonalAgentBehaviourView.svelte) — Read-only findings and evidence.
- [Administrator reports](../admin/agent-behaviour/README.md) — Collection status, links to settings and report deletion.
- [Dashboard tests](dashboard-reports.dom.test.ts) — List and detail navigation, action eligibility and stale reads on permission loss.
