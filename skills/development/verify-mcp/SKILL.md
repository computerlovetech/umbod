---
name: verify-mcp
description: >
  Verify an MCP tool change by having Codex and Claude Code use it on a throwaway server and checking what they leave stored. Use when asked to verify an MCP change against its Gherkin spec.
---

# Verify MCP

## Outcome

Every scenario in the spec, plus the unhappy paths and edge cases you add, is reported as passed, failed, or not verified, from what the agents left stored.

## Inputs

- Required: The Gherkin spec for the change, at any path, and the diff of the change.

## Rules

- R1: Judge by what the server stores, read with scripts/call_mcp.py; an agent's own reply counts for nothing.
- R2: Write every prompt yourself. Make it as realistic as possible: phrased the way a real user would ask, with realistic names and content, and never naming a tool. Design it so that a wrong implementation leaves a visibly different result stored.
- R3: Use a fresh server for every prompt, and require both Codex and Claude Code to pass.
- R4: Report only; change neither the code nor the spec.

## Workflow

1. Read the spec and the diff. List what to try: every spec scenario, then unhappy paths and edge cases the diff suggests and the spec does not cover. For each item, decide what a wrong implementation would leave stored, then choose the prompt wording and starting state that would expose it. Vary the prompts: vague, indirect, conflicting, unusual content, and requests the tool should refuse. Mark the items you added.
2. For each item and each agent: start a server with scripts/serve.py in the background, put it in the starting state, send the prompt with scripts/prompt.py, inspect the stored state with scripts/call_mcp.py, and stop the server with `kill PID`.
3. When a result is surprising, try a follow-up prompt on a fresh server before concluding.
4. Confirm no server is left running, then present the results.

## Decisions

| Condition | Action |
|---|---|
| No spec is given | Ask for it; start nothing. |
| An item cannot be triggered by a realistic prompt or set up on the server | Report it as not verified, with the reason. |
| An item fails | Finish the remaining items, then present every failure; offer no fix. |

## Output

Return:
- Per item: passed, failed, or not verified, and whether it came from the spec or was added.
- Per failure: the prompt, the agent, what was expected, and what was stored instead.

## References

- Run `scripts/serve.py` to start a throwaway server from the checkout; its `--help` covers the server kinds and setup files.
- Run `scripts/prompt.py` to send one prompt to Codex or Claude Code with only that server attached.
- Run `scripts/call_mcp.py` to call a tool or read a resource on the server yourself.
