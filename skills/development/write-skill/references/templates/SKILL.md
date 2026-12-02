---
name: verb-noun
description: >
  [Describe the capability]. Use when [specific task or trigger].
---

# [Skill title]

## Outcome

[Describe the observable result in one sentence. Workflow is required; omit any other section that does not apply.]

## Inputs

- Required: [Information or artifacts needed to proceed.]
- Optional: [Information that improves the result; omit this line and Default when there is none.]
- Default: [Assumption to use when the optional information is absent.]

## Rules

- R1: [One mandatory constraint; add R2, R3, and so on only for further real constraints.]

## Workflow

1. [Perform one action; add as many numbered steps as the task needs.]
2. [Validate the result using a named check.]

## Decisions

| Condition | Action |
|---|---|
| [A real branch point; add one row per further decision] | [The specific action to take.] |

## Output

Return:
- [Primary deliverable and its format; add one line per further item returned.]

## Completion criteria

- [Observable acceptance condition; add one line per further condition.]

## References

- Read `references/[file].md` when [specific condition].
- Run `scripts/[script]` to [specific deterministic operation].
