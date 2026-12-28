---
name: test-writing
description: >
  Guide writing and refactoring tests across pytest, Vitest, and Kind integration tests. Use when adding tests, changing fixtures or assertions, choosing test boundaries, or reviewing coverage and quality.
---

# Test writing

## Outcome

Tests prove observable behavior at the smallest suitable boundary with applicable verification completed.

## Inputs

- Required: Changed behavior, acceptance conditions, and affected test boundary.
- Optional: Existing tests, fixtures, timing data, and deployed-service risks.
- Default: Read only applicable references; choose the smallest boundary that proves behavior.

## Rules

- R1: Before writing or changing tests, identify behavior and boundary, then read the matching references; read multiple when applicable.
- R2: Broader tests must catch a distinct failure. Use FastAPI only when direct core or REST adapter tests cannot prove the HTTP behavior.
- R3: Follow repository AGENTS.md verification requirements independently; a required suite does not imply every change needs a new integration test.

## Workflow

1. Find existing tests for each changed behavior. Name its owning boundary and the distinct failure each broader test would catch.
2. Read references/pytest.md for Python, references/vitest.md for TypeScript or JavaScript, and both references/kind-integration.md and references/pytest.md for Kind services.
3. Apply the relevant practices. For browser checks, load ../../../skills/other/agent-browser-ui-check/SKILL.md.
4. Run applicable repository checks; investigate failures and rerun after corrections, reporting any unresolved blocker.

## Decisions

| Condition | Action |
|---|---|
| A business rule, state transition, or adapter contract | Focused unit or adapter test; keep the input matrix here. |
| HTTP or MCP parsing, response shape, or error mapping | Test pure mappings directly; verify wire contracts in process. |
| Deployed routing, verified identity, or cross-worker state | Kind test; assert what needs running services. |
| Rendering or interaction; layout or browser behavior | DOM test for rendering and controls; real browser for layout, navigation, or browser-specific behavior. |

## Output

Return:
- Changed tests and what they prove. For deletions, name the surviving test IDs and guarantees.
- Verification commands and observed results.
- Remaining coverage gaps or blocked checks.

## Completion criteria

- Each new case proves distinct behavior or a boundary risk; applicable verification passes.
- Deployed or browser risks are verified where needed; unresolved failures and limitations are explicit.

## References

- Read `references/pytest.md` when writing Python unit, adapter, contract, or in-process tests, or Kind service tests.
- Read `references/vitest.md` when writing TypeScript, JavaScript, reactive-state, or Svelte DOM tests.
- Read `references/kind-integration.md` when testing running services in a Kind cluster.
