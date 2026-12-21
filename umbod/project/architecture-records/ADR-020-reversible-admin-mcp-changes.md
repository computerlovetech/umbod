# ADR-020: Reserve destructive-action approval for irreversible changes in Admin MCP

- **Status:** Accepted
- **Date:** 2026-12-19
- **Scope:** Admin MCP operations, including connector publication and unpublication
- **Supersedes:** [ADR-018, rule 1](ADR-018-human-control-in-admin-mcp.md#decision) and its preservation of existing confirmation requirements for reversible changes

## Decision

Require fresh human approval through MCP elicitation or an authenticated GUI when an operation permanently removes a resource, configuration or data that can only be recovered by recreating it, rebuilding its configuration or restoring a backup. Show the target and irreversible effects before asking for approval.

Reversible state changes do not require this approval. **Publishing and unpublishing a connector require no separate confirmation.** The same applies to granting or revoking permissions, changing namespace access, enabling or disabling tools and changing exposure when the underlying resources and configuration remain intact.

Classify the full effect, not the operation name or database write. Removing a group's access is reversible by granting it again. Deleting the group and its grants requires reconstruction. If an operation combines both kinds of change, obtain approval before applying it.

Follow [ADR-021](ADR-021-human-interaction-priority-in-admin-mcp.md) when choosing how to request human interaction.

## Context and rationale

An administrator can restore access or republish a connector by changing the same resource's state. Recreating a deleted resource may require information that no longer exists. Human approval protects against that loss without interrupting routine administration.

## Consequences

Reversible changes can still interrupt access or expose tools. Authorization and readiness checks continue to apply. [ADR-018](ADR-018-human-control-in-admin-mcp.md) still governs approval safeguards and GUI-only secret entry. [ADR-019](ADR-019-authentication-prefill-in-admin-mcp.md) still requires GUI confirmation of authentication settings.

## Confidence and reevaluation

The [current publication workflow](../../docs/reference/built-in-tools.md) separates publication from activation and grants but still prompts for confirmation. This decision changes the policy, not the implementation. Reassess an operation if its reverse action stops restoring the prior state without reconstruction.
