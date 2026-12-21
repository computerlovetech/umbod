# ADR-019: Allow authentication prefill in Admin MCP

- **Status:** Accepted
- **Date:** 2026-12-19
- **Scope:** Authentication configuration in Admin MCP
- **Supersedes:** [ADR-018, rule 3](ADR-018-human-control-in-admin-mcp.md#decision) only

## Decision

Agents may propose an authentication method and prefill non-secret authentication settings. A human must review and explicitly confirm the final configuration in the Umbod web app or an embedded MCP App before it takes effect. The human may accept the proposal unchanged or edit it first. Opening the form or answering an elicitation prompt is not confirmation of authentication settings.

Follow [ADR-021](ADR-021-human-interaction-priority-in-admin-mcp.md) when choosing how to request human interaction.

## Context and rationale

The human controls which configuration takes effect by confirming it in the GUI. Requiring them to reselect a method they agree with adds work without changing who makes the decision.

## Consequences

The GUI must show the proposed settings and allow changes before confirmation. This applies even when no secret is required. [ADR-018](ADR-018-human-control-in-admin-mcp.md) still requires GUI-only secret entry and explicit approval of destructive effects.

## Confidence and reevaluation

The [connector setup workflow](../../docs/reference/built-in-tools.md) already supports authentication proposals for browser review. Reevaluate if a review surface cannot show the effective settings or ensure that only the confirmed configuration is applied.
