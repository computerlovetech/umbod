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

- R1: Use the Single Responsibility Principle as the primary criterion for Slopo findings. Similarity alone never justifies consolidation. Share code only when it has the same responsibility and reason to change.
- R2: Keep embeddings local. Never send source to remote embedding services.
- R3: Treat findings as advisory. Never suppress them just to clear a report.

## Workflow

1. For API changes, run `uv run --locked vulture` in `umbod/api`. Keep the 100% minimum confidence configured in `pyproject.toml`. Do not lower it, even after refactors.
2. For frontend changes, run `bun run knip` in `umbod/frontend` for unused files, exports, types and dependencies.
3. For Python or TypeScript changes, run `uvx --python 3.14 slopo@0.9.1 agent-review --config-version=1` from the repository root for similar logic. Append `--base=<ref>` for branch reviews. Slopo does not scan Svelte markup.
4. Check callers, registration, contracts and domain boundaries. For each Slopo match, ask what change would require both implementations to change together. Keep independent policies separate. If only a mechanism is shared, extract just that mechanism through composition. Rerun affected checks after fixes.

## Decisions

| Condition | Action |
|---|---|
| Vulture exits 3 or Knip reports issues | Review the findings rather than treating them as scanner failures. |
| First Slopo run | With Ollama running, pull the model with `ollama pull unclemusclez/jina-embeddings-v2-base-code`, then initialize the index as below. |
| Index missing or too many units to embed | From the root, run `uvx --python 3.14 slopo@0.9.1 index`, then `uvx --python 3.14 slopo@0.9.1 embed`. Retry the review. |
| A check cannot run | Report the blocker and continue with independent checks. |

## Output

Return:
- Findings attributable to the change, with locations and actions. Justify Slopo recommendations by shared or independent reasons to change.
- Checks run and their results.
- Any gaps in coverage.

## Completion criteria

- Each applicable check ran or has a reported blocker.
- Suspected leftovers and duplicates were verified against actual usage or flagged for review.

## References

- None required.
