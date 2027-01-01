---
description: Explore activity and read diagnostic reports from agents in Umbod.
---

# Dashboard

**Dashboard** opens on **Activity**. Switch to **Agent behaviour** to read reports submitted by agents. These are separate sources: turning on diagnostic reporting does not enable telemetry, and collecting telemetry does not enable diagnostics.

## Activity

You see your own activity by default. Administrators can select **All users** to see everyone's activity, including their own, or **My activity** to return to personal reports. Neither view includes exports without a verified owner.

Changing views or refreshing a report keeps your selection. Switching between **My activity** and **All users** clears filters and opens **MCP requests** for the last 7 days. Reopening the dashboard starts with your own activity.

Choose 7 days, 30 days or a custom UTC range of up to 90 days. **Overview** compares harnesses and shows daily counts and recent operations. Select a harness or narrow the period to investigate a change. **Conversations** shows only operations with a reliable conversation identity. Operations without one still appear in the overview.

Use **Agents**, **Models** and **Tools** to compare invocations, requested models and tool executions. A blocked tool is not an execution failure. **Usage & cost** shows observed token counts. A dash means the measurement is unavailable, not zero. Partial counts may exclude overlapping or ambiguous reports. Umbod does not estimate a bill from token counts.

**MCP requests** counts calls received by Umbod separately. A tool execution and its MCP request can describe the same work, so don't add the two totals. **Collection health** shows when batches arrived and whether processing is pending or failed. These two views use the time range, not the harness filter.

### If activity is missing

1. Check that the selected period includes the operation and clear any harness filter.
2. Check that your agent [sends logs to Umbod](connect-agents.md#send-agent-logs-to-umbod). If you self-host, check [collection and analytics storage](../self-host/telemetry.md).
3. Check **Collection health** for retained batches. Not every export identifies an operation. An empty view does not prove that the agent did nothing.

## Agent behaviour

Open **Dashboard → Agent behaviour** and select a report to read it. You can bookmark the report directly. Users can read their own reports; administrators can review reports from all users. Reports describe what agents say happened, not independently verified activity.

## Agent diagnostics

Reporting defaults on with implicit Local simulation and off otherwise. A saved setting takes precedence, including after a restart. With diagnostics on, an agent can file a report when it hits an obstacle in Umbod, following a playbook you write.

1. Open **Administration → System settings → Agent diagnostics**.
2. Enable reporting.
3. Enable a playbook with at least one enabled pattern.

**Check:** ask a connected agent to submit a test diagnostic report. It answers with a `report_id`.

Find the report in **Dashboard → Agent behaviour**. Reports are deleted after 30 days. Turning reporting off stops new reports and keeps the existing ones and the playbook.
