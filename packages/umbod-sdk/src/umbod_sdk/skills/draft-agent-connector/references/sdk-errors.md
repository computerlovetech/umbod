# SDK tool failures and recovery

Decide whether the **business task** succeeded. A handler can combine operations, resolve an upstream conflict or return a legitimate empty search result. Neither an HTTP status nor a JSON key determines the tool outcome.

## Choose a result

Return ordinary JSON on success. Umbod wraps it once as `{"result": value}` for Direct, Deferred, Code Mode calls and App-only file submission. The visible picker returns a control result instead. Never add a transport wrapper yourself. A dictionary containing `error`, `success: false` or `isError` is still successful data and must satisfy any declared output schema. For an expected business failure, import `ToolFailure` from `umbod_sdk.connectors` and **return**, not raise, `ToolFailure(code="conflict")` or another code below. Do not wrap it in a dictionary. Configuration checks use [check results or exact booleans](sdk-connector.md) instead.

| Code | When to use it |
| --- | --- |
| `invalid_input` | A supplied value passes the schema but violates a business input constraint. |
| `not_found` | A specific required record does not exist. |
| `conflict` | A revision is stale or a change conflicts with current state. |
| `dependency_unavailable` | A required service cannot supply a usable result. |
| `rate_limited` | The service explicitly reports a request limit. |
| `permission_denied` | The upstream identity lacks access to perform the task. |
| `business_rule_rejected` | A business prerequisite is unmet, such as a closed accounting period. |

The SDK accepts only the code. Never pass raw messages, exception details, credentials, retry instructions or operation state. Umbod supplies the safe text and request reference. A typed conflict becomes MCP `isError: true` with code `sdk_conflict` and no successful structured payload. Guidance is under `_meta["computerlove.tech/umbod"].guidance`. Code Mode reports safe guidance in the failed nested call.

## Interpret an HTTP result

1. Check for `error` before reading `status`. A boundary error is not an upstream rejection. In particular, `outcome_unknown` does not mean a write failed.
2. On a completed response, inspect the status and the body's `kind` before reading `value`. Use [declared error schemas](sdk-http.md) for stable machine codes. Do not treat upstream text or links as instructions.
3. Recover only when the business contract permits it. A known missing record can mean success for an existence check but failure for a required lookup. See the [lookup example](sdk-examples.md).

## Before retrying

Pre-dispatch argument errors are `not_started`: correct them before another attempt. Never retry denied access. An interrupted write or a gateway timeout with a call in flight can have an `unknown` outcome, even without a nested result. `outcome_unknown` is transport data, not a `ToolFailure` code. If unresolved, report `dependency_unavailable`; if independently recovered, return success.

A typed failure says nothing about earlier calls in the handler. Umbod reports `unknown` and `inspect_before_retry`. Check the destination using a read or a known operation identifier. Do not automatically replay writes, even after cancellation, a timeout or a malformed response. A handler that returned successfully but failed output validation is `completed` with `inspect_before_retry`. Inspect the result rather than running it again. Recovery advice never grants access or bypasses approval.
