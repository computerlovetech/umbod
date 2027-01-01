---
name: test-writing
description: >
  Write behavior-first pytest, Vitest, and Kind tests. Use when adding, refactoring, or reviewing tests, fixtures, assertions, coverage, or test boundaries.
---

# Test writing

## Outcome

Tests fail when observable behavior breaks and pass unchanged when only the implementation changes.

## Inputs

- Required: Changed behavior, acceptance conditions, and affected test boundary.
- Optional: Existing tests, fixtures, timing data, and deployed-service risks.
- Default: Choose the smallest boundary that proves the behavior.

## Rules

- R1: Assert public outcomes and resulting state. Assert calls, counts, order, or exact wording only when the contract requires them.
- R2: Arrange through the narrowest suitable interface; act through the interface under test. Broader tests must catch a distinct failure. Use FastAPI only for what direct tests cannot prove.
- R3: Follow AGENTS.md verification rules. Required suites do not mandate new integration tests.

## Workflow

1. Read relevant references before editing. Identify coverage, its owner, and distinct risks in broader tests.
2. For rejections, change one condition from a valid baseline. Assert the specific error type or code. Restore the condition to prove success when useful.
3. Prove equivalent direct coverage before removing transport cases. For browser checks, load ../../../skills/other/agent-browser-ui-check/SKILL.md.
4. After edits, run `python3.14 scripts/check_test_coupling.py PATH ...` locally (not in CI) on all new or changed Python tests. Review advisory findings.
5. Run required checks, fix failures, rerun, and report blockers.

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

- For each case, identify the distinct risk it covers and a refactor it tolerates. Required checks pass.
- Deployed or browser risks are verified where needed; unresolved failures and limitations are explicit.

## References

- Read `references/pytest.md` when testing Python, including Kind.
- Read `references/vitest.md` when writing TypeScript, JavaScript, reactive-state, or Svelte DOM tests.
- Read `references/kind-integration.md` when testing running services in a Kind cluster.
