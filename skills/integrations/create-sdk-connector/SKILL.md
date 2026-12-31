---
name: create-sdk-connector
description: >
  Build or extend an Umbod integration with an external API. Use when asked to create a connector, turn an API into agent tools, or “build me a Slack integration that sends direct and channel messages”. Not for calling existing tools.
---

# Create an SDK connector

## Outcome

Prepare an SDK connector revision for the requested business actions.

## Inputs

- Required: Service and desired actions.
- Optional: API documentation or existing draft.
- Default: Check for an existing integration first.

## Rules

- R1: Use the live Umbod guide, not cached SDK instructions.
- R2: Leave secrets to browser setup. Never request them in chat.
- R3: Get separate approval for publication, group creation, access changes and live actions. Use the live guide’s inspected registration for grants and overrides, never a group name alone. If registration changes or a save is uncertain, inspect group grants and connector configuration again. Never replay a change against a recreated group.

## Workflow

1. Read `umbod://admin/sdk-connectors/authoring` through Umbod MCP.
2. Follow its SDK reference links as needed. Check the service’s official API documentation.
3. Follow the guide to create or update the draft and validate the exact revision.
4. Check the validation result before following the guide’s submission or revision review path.

## Decisions

| Condition | Action |
|---|---|
| Goal unclear | Ask which actions the user needs. |
| Existing tools suffice | Offer to use them instead. |
| Validation fails | Correct the draft and validate the new revision. |
| Guide or tools unavailable | Stop and ask an administrator to check MCP access and SDK authoring. |

## Output

Return:
- Available connector, draft and revision IDs.
- Validation results and any blockers.
- Next steps and any review URL unchanged.

## Completion criteria

- The user knows what was verified and what still needs approval.
- Offline validation is distinguished from live testing.

## References

- None required.
