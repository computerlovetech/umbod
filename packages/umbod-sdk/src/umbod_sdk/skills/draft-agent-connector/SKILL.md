---
name: draft-agent-connector
description: >
  Author and test Umbod connectors. Use when drafting or editing a portable single-file connector or a trusted Pydantic plugin.
---

# Draft Agent Connector

## Outcome

A connector in the requested format, with passing offline tests.

## Inputs

- Required: Connector format and the tools or behavior the user wants.
- Optional: Existing source, upstream API contract, and redacted response fixtures.
- Default: Preserve the format of an existing connector when the user is not asking to migrate it.

## Rules

- R1: Confirm the format before opening a reference; do not ask again if the request already answers it.
- R2: Never ask for secrets or run tests against a live API.
- R3: Stop at authoring and offline verification; do not change packaging, deployment, or runtime wiring.

## Workflow

1. Identify the format from the request and source. If unclear, ask whether the connector is a portable file or a trusted plugin. For portable connectors, clarify whether it reads, writes or works offline before choosing references.
2. Open the relevant references below. For portable HTTP, start with the connector and HTTP references.
3. Confirm the wanted tools and upstream contracts before implementing the requested behavior.
4. Run the connector's offline tests using pytest and report what passed.

## Decisions

| Condition | Action |
|---|---|
| The user is unsure about the format | Explain that portable is a sandboxed single file with explicit schemas and optional declared HTTPS operations against an administrator-bound origin; draft validation and configuration checks stay offline. Ask which they need. |
| A portable connector does not call an API | Start with the portable connector reference; skip HTTP. |
| A test fails | Fix the connector or its offline fixture, then rerun the tests. |
| An upstream contract cannot be confirmed | Report the missing information; do not invent endpoints or fields. |

## Output

Return:
- Connector and test file paths.
- Offline verification results.
- Unresolved contract gaps or runtime limitations.

## Completion criteria

- The connector matches the selected format and requested tools; its check returns an SDK configuration result.
- Its offline tests pass without credentials or network access, or the blocker is reported.

## References

- Read `references/portable-connector.md` when authoring a single-file connector with explicit JSON schemas.
- Read `references/portable-http.md` when a portable connector declares HTTP targets or uses the SDK's HTTP test boundary.
- Read `references/portable-errors.md` when handling tool failures and recovery.
- Read `references/portable-testing.md` when testing offline or checking sandbox parity.
- Read `references/portable-examples.md` when adapting an offline or HTTP example.
- Read `references/trusted-plugin.md` when authoring or editing an installed Pydantic plugin.
