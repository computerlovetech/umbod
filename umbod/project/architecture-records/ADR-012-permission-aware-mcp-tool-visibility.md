# ADR-012: Permission-aware MCP tool visibility

- **Status:** Accepted
- **Date:** 2026-11-01
- **Scope:** All Umbod MCP tool discovery paths

## Decision

Hide a tool from an agent if the tool's permission rules do not allow the agent to call it under the current login. Evaluate those rules for the caller in the requested endpoint scope. If permission to call the tool cannot be established, hide it.

Apply the same rule to tool listing, search, code-mode discovery, and connector-scoped discovery. Publication, availability, and endpoint restrictions still apply.

Discovery answers **“May this caller invoke this tool?”** It does not answer **“May this caller perform this action on this resource?”** Discovery does not require proof that the caller can access at least one resource. Resource authorization is outside the scope of this decision.

## Context and rationale

Advertising a tool that the caller cannot invoke misleads the agent. Hiding a callable tool because a particular target would be denied conflates two separate permission checks.

For example, an administrator tool restricted to administrators must not appear for a login without that membership. By contrast, a caller allowed to invoke `filesystem_delete_file` may discover it even if they cannot currently delete any file. The filesystem checks permission to delete the requested file when the tool runs. Visibility grants no access to the file.

## Alternatives considered

- **List tools regardless of call permission.** This advertises capabilities the caller is not allowed to use.
- **Require at least one accessible resource.** This makes tool discovery depend on resource grants even when those grants are not part of the tool's call permissions.

## Consequences

Discovery must keep callers' tool lists isolated. Every invocation must independently enforce current call permissions and applicable operation and resource permissions. Knowing a tool's name, retaining it after revocation, or obtaining approval does not bypass those checks.

[ADR-008](ADR-008-event-synchronized-tool-runtime.md) continues to govern discovery I/O, synchronization, and execution authority. This decision requires no filesystem grant scan or resource eligibility projection.

Tests should distinguish a login denied access to a tool from a login allowed to call it but denied access to the requested resource. They should also cover concurrent callers and invocation after permission revocation.

## Supporting material

- [Administrator tool authorization](../../api/src/umbod/mcp/administrator/authorization.py)
- [Filesystem tool visibility](../../api/src/umbod/mcp/filesystem/discovery/authorization.py)
- [Filesystem resource authorization](../../api/src/umbod/core/filesystem/authorization/ports.py)
