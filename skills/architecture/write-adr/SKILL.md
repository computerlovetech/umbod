---
name: write-adr
description: >
  Write a concise Architecture Decision Record and keep the dedicated ADR index current. Use when explicitly invoked by the user only.
disable-model-invocation: true
---

# Write an Architecture Decision Record

## Outcome

An explicitly requested ADR records a factual decision and keeps the architecture index synchronized.

## Inputs

- Required: Explicit user invocation, consequential decision, and essential rationale.
- Optional: Established acceptance, owners, advice, evidence, and related records.
- Default: Use Proposed status; label material unknowns and omit inapplicable optional fields.

## Rules

- R1: Apply only when explicitly invoked by the user; read references/guide.md completely before applying. Writing an ADR never authorizes implementation.
- R2: Never invent rationale, evidence, alternatives, advice, owners, confidence, or approval; use Accepted only when team acceptance is established.
- R3: Preserve accepted text; changes require a new ADR. On accepted replacement, synchronize dated supersession links both ways.
- R4: Maintain ADR entries in `umbod/project/architecture-records/index.md`. Leave `AGENTS.md` unchanged unless its pointer to the ADR index is missing or incorrect; never list individual ADRs there.

## Workflow

1. Confirm explicit invocation; read the guide, repository instructions, ADR index, and related records.
2. Draft in the repository's ADR directory using the guide's template and the next number after the highest existing ADR.
3. Update lifecycle metadata as needed and synchronize the dedicated index, preserving topic groups and reading guidance.
4. Review factual accuracy, brevity, template coverage, and ADR and index links.

## Decisions

| Condition | Action |
|---|---|
| Explicit invocation, decision, or essential rationale is missing | Do not create a record; ask for the missing authorization or facts. |
| Acceptance or optional metadata is absent | Use Proposed, label material unknowns, and omit inapplicable fields. |
| Review finds invented claims or index/link mismatches | Remove unsupported claims, repair synchronization, and rerun review. |
| Recovery fails | Stop the affected ADR work and report the blocker without inventing consensus. |

## Output

Return:
- Changed ADR and index paths, plus `AGENTS.md` only if its index pointer was added or corrected.
- Factual, template, lifecycle, index, and link review results.
- Unresolved questions and implementation authorization limitations.

## Completion criteria

- The explicitly requested record uses grounded content and established status without rewriting accepted decisions.
- All records have current index entries; applicable supersession links and dates agree in both directions.

## References

- Read `references/guide.md` when applying the skill; it contains the full workflow and mandatory ADR template.
