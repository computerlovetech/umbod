# ADR-018: Human control and trust boundaries in Admin MCP

- **Status:** Accepted
- **Superseded in part:** [ADR-019](ADR-019-authentication-prefill-in-admin-mcp.md) replaces rule 3 as of 2026-12-19. Agents may prefill non-secret authentication settings; a human must confirm the final configuration in the GUI.
- **Superseded in part:** [ADR-020](ADR-020-reversible-admin-mcp-changes.md) replaces rule 1 and the preservation of confirmation requirements for reversible changes as of 2026-12-19. Publication and unpublication are reversible.
- **Date:** 2026-12-19
- **Scope:** All Admin MCP operations, including workflows completed in the Umbod web app or an embedded MCP App

## Decision

Agents may prepare administrative changes. Humans must approve destructive actions, enter secrets and choose authentication settings. These rules apply to the effects of an operation, regardless of its name or how it is invoked.

1. **Every deletion or other destructive action requires fresh human approval.** Show the exact target and consequences before making the change. Obtain explicit confirmation through MCP elicitation or an authenticated GUI. A chat message, an agent-supplied approval flag or a previous approval is not sufficient.
2. **Only humans enter secrets, and only in a GUI.** The agent may prefill non-sensitive fields. The human supplies any required secret directly in the Umbod web app or an embedded MCP App. Submit it directly to the trusted backend. Never pass secret values through tool arguments, results, metadata, elicitation, handoff URLs or logs.
3. **Only humans select or change authentication settings, and only in a GUI.** The agent may prepare the rest of the form. The human must actively choose the authentication configuration, even when it requires no secret. A yes/no elicitation prompt cannot replace that choice.

The rules are cumulative. If a change also has destructive effects, the GUI may collect the required inputs and explicitly confirm those effects in the same workflow. Opening a form is not approval.

Follow [ADR-021](ADR-021-human-interaction-priority-in-admin-mcp.md) when choosing how to request human interaction.

## Context and rationale

An administrator's permission to perform an operation does not establish their intent to approve a particular change. Likewise, an agent can prepare a connector without seeing credentials or deciding how it authenticates. Separating preparation from these decisions keeps sensitive values out of the conversation and lets the human review the actual change.

## Consequences

- Bind approval to the exact change and authenticated participants. Make it short-lived and single-use. Recheck authorization and current target state before execution. If the proposed change no longer matches what the human reviewed, require fresh approval.
- If the required interaction is unavailable, declined, cancelled, expired or invalid, do not apply the change. A client without embedded Apps can hand off to the web app, not to chat for secret entry or authentication selection.
- Return only safe status and next steps to the agent. Workflows requiring human interaction cannot run unattended. This decision does not change credential storage ownership or relax existing confirmation requirements.

## Confidence and reevaluation

Existing Admin MCP confirmation and browser review workflows demonstrate the separation between preparation and approval. Support for secure embedded forms across clients remains unverified. Reevaluate through a new ADR if a client cannot isolate sensitive inputs from the agent or reliably establish human approval.

## Supporting material

- [ADR-014: Confirmation and elicitation](ADR-014-built-in-mcp-response-guidance.md#confirmation-and-elicitation) — protocol and replay protections.
- [ADR-017: Keep Admin MCP independent of deployment](ADR-017-deployment-independent-admin-mcp.md) — proposed deployment and browser review boundaries.
- [Built-in tools](../../docs/reference/built-in-tools.md) — existing administrator operations and setup workflows.
