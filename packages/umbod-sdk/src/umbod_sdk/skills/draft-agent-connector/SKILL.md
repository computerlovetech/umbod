---
name: draft-agent-connector
description: >
  Author and test Umbod connectors. Use when drafting SDK source, extending a connector, checking an MCP revision or preparing a Hatchling distribution.
---

# Draft an Umbod connector

## Outcome

One sandboxed source bundle covers the requested capabilities and passes the relevant offline checks.

## Inputs

- Required: Business actions and intended read or write effects.
- Optional: Existing source, delivery route, upstream contract and redacted fixtures.
- Default: Preserve the delivery route and work offline.

## Rules

- R1: Use the same SDK declarations for packages and MCP drafts. Never import untrusted source on the host.
- R2: Leave credentials and authentication confirmation to the administrator GUI. Never probe a live API.
- R3: Stop at authoring and offline verification. Do not deploy, grant access or publish.

## Workflow

1. Confirm required capabilities and any upstream contract. Inspect the complete source including extras.
2. Read the connector reference and any relevant HTTP or packaging guidance. Keep declarations in connector.py.
3. Implement the requested behavior and cover success, rejected inputs and uncertain writes with offline fixtures.
4. Run pytest on trusted fixtures. Check packaged projects with `umbod-sdk connectors check`; validate the exact bundle with host `validate-sources` or MCP revision validation.

## Decisions

| Condition | Action |
|---|---|
| Action or API contract unclear | Ask for the missing behavior or documentation instead of inventing fields. |
| No destination specified | Prepare source only, without choosing an installation or creating a shared draft. |
| Validation fails | Correct the source or declaration, then check the complete replacement. |
| Verification remains blocked | Stop and report the failed step and unverified behavior. |

## Output

Return:
- Source and test paths or exact draft and revision IDs.
- Checks, environment and verified digest when available.
- Remaining limitations and review steps.

## Completion criteria

- The full bundle exposes the requested capabilities without embedded secrets.
- Verification distinguishes structural checks, sandbox validation and actual handler tests.

## References

- Read `references/sdk-connector.md` when defining schemas, handler binding and settings.
- Read `references/sdk-http.md` when declaring approved HTTP operations.
- Read `references/sdk-errors.md` when handling failures and recovery.
- Read `references/sdk-testing.md` when testing offline and checking sandbox parity.
- Read `references/sdk-examples.md` when adapting offline or HTTP connectors.
- Read `references/packaged-source.md` when packaging reviewed source as inert wheel data.
