---
name: check-maintainability
description: >
  Find dead code, duplicate logic and leftover legacy implementations. Use when reviewing API or frontend changes.
---

# Check maintainability

## Outcome

Identify code the change made obsolete or duplicated, including in untouched files.

## Inputs

- Required: API or frontend changes to review.
- Optional: Git base ref for a branch review.
- Default: Review uncommitted changes against HEAD.

## Rules

- R1: Treat findings as advisory. Check callers, framework registration, public contracts and domain boundaries before deleting or merging code.
- R2: Keep embeddings local. Never send source to remote embedding services.
- R3: Do not suppress findings just to clear a report.

## Workflow

1. For API changes, run `uv run --locked vulture` in `umbod/api` for unreachable code and unused arguments. After refactors, also run `uv run --locked vulture --min-confidence 60` for unused functions and classes.
2. For frontend changes, run `bun run knip` in `umbod/frontend` for unused files, exports, types and dependencies.
3. For Python or TypeScript changes, run `uvx --python 3.14 slopo@0.9.1 agent-review --config-version=1` from the repository root for similar logic. Append `--base=<ref>` for branch reviews. Slopo does not scan Svelte markup.
4. Trace removed callers and compare old and new implementations. Separate regressions from existing findings and rerun affected checks after fixes.

## Decisions

| Condition | Action |
|---|---|
| Vulture exits 3 or Knip reports issues | Review the findings rather than treating them as scanner failures. |
| First Slopo run | With Ollama running, pull the model with `ollama pull unclemusclez/jina-embeddings-v2-base-code`, then initialize the index as below. |
| Index missing or too many units to embed | From the root, run `uvx --python 3.14 slopo@0.9.1 index`, then `uvx --python 3.14 slopo@0.9.1 embed`. Retry the review. |
| A check cannot run | Report the blocker and continue with independent checks. |

## Output

Return:
- Findings attributable to the change, with file locations and recommended actions.
- Checks run and any gaps in coverage.

## Completion criteria

- Each applicable check ran or has a reported blocker.
- Suspected leftovers and duplicates were verified against actual usage or flagged for review.

## References

- None required.
