# ADR-021: Human interaction priority in Admin MCP

- **Status:** Accepted
- **Date:** 2026-12-21

## Decision

Keep the authorization and security rules in [ADR-018](ADR-018-human-control-in-admin-mcp.md), [ADR-019](ADR-019-authentication-prefill-in-admin-mcp.md) and [ADR-020](ADR-020-reversible-admin-mcp-changes.md). Choose the first secure, eligible option for the full operation:

- **No human interaction required:** proceed directly.
- **Confirmation only:** MCP elicitation, then MCP App, then authenticated browser.
- **Human configuration, authentication review or secret entry:** MCP App, then authenticated browser. Never use elicitation.

Every human workflow must support completion in an authenticated browser and in a secure MCP App where eligible. When configuration also requires confirmation of irreversible effects, collect that confirmation in the same GUI review.

Fall back only before interaction begins and only if a higher-priority option is unsupported or ineligible. Never fall back after a decline, cancellation, invalid, expired, stale or replayed response, or uncertain outcome. If no secure option is eligible, fail closed.
