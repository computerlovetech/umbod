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

- R1: Identify the behavior and boundary; read all applicable references before editing tests.
- R2: Arrange through the narrowest suitable interface; act through the interface under test. Broader tests must catch a distinct failure. Use FastAPI only for what direct tests cannot prove.
- R3: Follow AGENTS.md verification rules. Required suites do not mandate new integration tests.

## Workflow

1. Find existing tests for each changed behavior. Name its owning boundary and the distinct failure each broader test would catch.
2. Read references/pytest.md for Python, references/vitest.md for TypeScript or JavaScript, and both references/kind-integration.md and references/pytest.md for Kind services.
3. Prove equivalent direct coverage before removing transport cases. For browser checks, load ../../../skills/other/agent-browser-ui-check/SKILL.md.
4. Run applicable repository checks; investigate failures and rerun after corrections, reporting any unresolved blocker.

## Decisions

| Condition | Action |
|---|---|
| A business rule, state transition, or adapter contract | Focused unit or adapter test; keep the input matrix here. |
| HTTP or MCP parsing, response shape, or error mapping | Test validation matrices directly; keep representative wire failures and distinct transport contracts. |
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
