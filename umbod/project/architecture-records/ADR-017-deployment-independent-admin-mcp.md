# ADR-017: Keep Admin MCP independent of deployment

- **Status:** Proposed
- **Date:** 2026-12-13
- **Scope:** Admin MCP tool definitions, reuse of core services and composition across all supported hosts

## Decision

**Deployment and hosting types must not change product functionality.** With equivalent permissions and feature settings, users must be able to complete the same workflows, including browser review, on every deployment.

**Admin MCP owns one tool contract and one composition root. Hosting decides how to authenticate callers and serve the application, never which administration operations it implements.** This applies whether Admin MCP runs alongside public MCP or on a separate endpoint.

**Administrator tools and their administrative state are global to all administrators of the same Umbod instance.** A setup request is shared administrative state, not private to the administrator who initiated it. This does not grant access to non-administrators, share personal credentials or bypass existing authorization and confirmation checks.

Every host that enables Admin MCP must register the complete tool set through the same composition root. Hosting supplies dependencies, not a selection of tools. Tool definitions and composition must not depend on deployment settings or concrete authentication providers. For equivalent permissions, scope and feature settings, administrators must discover the same tools, operations and schemas on every deployment.

**Admin MCP must reuse the same core application services as REST for equivalent operations.** If shared behaviour exists only in a REST handler, move it into core and have both adapters call it. Do not duplicate business rules, readiness checks, authorization decisions, mutations or transaction handling in MCP.

Admin MCP may add only behaviour specific to the MCP interaction, such as request validation, mapping the authenticated caller to a principal, human elicitation, safe result formatting and recovery guidance. These steps must not replace or bypass core checks.

Follow [ADR-021](ADR-021-human-interaction-priority-in-admin-mcp.md) when choosing how to request human interaction.

## Context and rationale

The original [composition](../../api/src/umbod/mcp/administrator/composition.py) registered connector setup only for packaged Local with a particular OAuth provider and selected a different portable submission response. A single registration path lets each tool be defined once without requiring every host to opt in separately.

## Alternatives considered

- **Keep deployment branches and check parity in review.** This keeps host-specific checks close to registration but makes every new tool another opportunity for drift.
- **Compare tool names alone.** This is cheap but misses changes to operation variants, submission metadata and schemas.

## Consequences

- For each parity operation, identify the core service used by REST and verify that Admin MCP calls it. Test shared behaviour in core and MCP-specific behaviour at the tool boundary.

- Semgrep guards the dependency boundary and rejects conditional tool registration and hosts registering individual tool families. It cannot prove availability at runtime. Compare the administrator descriptors returned by each host, not just tool names.
- Browser review uses the workspace’s administrator authentication and preserves same-origin checks, explicit confirmation and credential protection.

## Confidence and reevaluation

The existing deployment branch demonstrates the risk of divergent tool sets. Reevaluate through a new ADR if a supported host requires a different administrator contract.

## Supporting material

- [ADR-004: One backend API](ADR-004-single-backend-api-and-desktop-boundary.md) and [ADR-008: Tool runtime](ADR-008-event-synchronized-tool-runtime.md)
- [ADR-014: Built-in responses](ADR-014-built-in-mcp-response-guidance.md) and [ADR-015: Self-describing tool contracts](ADR-015-self-describing-built-in-mcp-tool-contracts.md)
- [Production design rules](../../../.semgrep/production-design.yml)
