# ADR-016: Explicit Outcomes and Exception Boundaries

- **Status:** Proposed
- **Date:** 2026-12-06
- **Scope:** Umbod backend application code, dependency adapters, and public response boundaries

## Decision

Return typed results for outcomes the caller is expected to handle. Raise when an operation cannot uphold its contract and the caller has no defined result to act on. Translate exceptions only where the boundary changes their meaning, how the caller can respond, or what can safely be disclosed. The same rules apply whether the failure originates in our code, a library, or an external service.

### 1. Do not suppress unexpected failures

Let unexpected exceptions reach the layer that owns recovery or reporting. Do not replace them with a success, an empty result, or a default that could be mistaken for success. Do not use a pass-only handler or broad suppression to keep an operation moving.

Best-effort work must be explicitly optional. If an access-log delivery fails, the HTTP response still stands and the delivery failure is counted separately. Required writes and acknowledgements are not best-effort. Report application diagnostics through the mechanism in [ADR-013](ADR-013-signal-owned-application-logging.md).

### 2. Use result types for expected outcomes the caller handles

Use named variants when the caller can take different actions: proceed, deny, correct input, or report a dependency as unavailable. Include only the data the caller needs. Use the smallest type that distinguishes the outcomes; a universal `Result` wrapper is not required. Do not use exceptions to branch on ordinary validation or absence inside code we control.

- **Optional lookup:** `find_owner()` returns `Ownership | NoOwnership`. A caller handles absence explicitly. The strict `get_owner()` still raises when ownership is required; a database failure is not `NoOwnership`.
- **Policy check:** HTTPS target validation returns either an encoded target or a denial. The transport maps denial to its existing `HttpPolicyDenied` contract before DNS, connection setup, or credential lookup.

### 3. Translate exceptions at a boundary, not at every layer

Do not catch and raise a differently named exception just to relabel it, or catch solely to log and rethrow. A justified translation converts a known dependency failure into a stable application outcome, preserves a strict public contract, or prevents unsafe detail from crossing a boundary. Catch the narrowest applicable exception around the operation that can raise it. A broader catch belongs only at a narrow isolation boundary with an explicit contract; it must not include unrelated work or intercept cancellation or process interrupts.

- **Dependency adapter:** Registry search returns `RegistryUnavailable` for known upstream request or response-validation failures, rather than returning an empty `RegistryPage`. REST renders unavailability as a safe `502`.
- **Sanitization boundary:** Archive replay maps parser, normalizer, and projection-validation failures to a fixed `ReplayNormalizationFailed`, without retaining a cause or context that can reveal archive data. Storage failures remain outside that translation. Preserve causal evidence where safe; hiding a traceback in display alone does not remove its exception context.

### 4. Report the state left behind

- **Transactions:** Returning normally may commit. Validate before mutating, or ensure rollback before returning a rejection after mutation.
- **Confirmed and unconfirmed work:** A confirmed configuration save remains saved if the subsequent readiness check is unavailable. Report the follow-up failure separately. If commit cannot be confirmed, do not report success or advise a blind retry. [ADR-014](ADR-014-built-in-mcp-response-guidance.md) defines how built-in MCP tools report execution state.
- **Cleanup and cancellation:** Complete required cleanup, then preserve the primary failure or caller cancellation. Make secondary cleanup failures visible without replacing the primary failure. Surface cleanup-only failures and do not swallow process interrupts. A test that requests cancellation should distinguish it from cancellation of the test itself.

## Context and rationale

The exception-handling audit found that identical-looking handlers served different purposes: some hid failures; others treated a timeout as a normal polling interval or joined a task deliberately cancelled by a test. Removing them mechanically caused regressions. Fixing those sites required spelling out the operation's contract, not simply choosing between `try` and `if`.

## Alternatives considered

- **Use exceptions for all non-success outcomes.** Keeps the success type simple, but makes routine caller branches implicit and can blur denial, absence, and operational failure.
- **Return a result for every failure.** Makes branching explicit, but forces callers to handle failures they cannot recover from and can hide bugs or accidentally commit a failed transaction. Use results where they carry a meaningful decision instead.

## Consequences

Result variants and translations become part of the caller contract. Tests should verify the visible outcome, resulting state, safe diagnostics, and cancellation where applicable. Static checks can flag pass-only handlers and blanket suppression; review still decides whether a catch or result matches the contract. This decision does not require migrating unrelated code or changing existing public responses.

## Confidence and reevaluation

The audit and regression fixes provide concrete examples, not evidence that every backend contract already follows this policy. Reevaluate if repeated adapter translations or recurring caller mistakes show that the local result types no longer communicate the required actions or state reliably.

## Supporting material

- [Exception-handling advisory rules](../../../.semgrep/python-advisory.yml)
- [Filesystem ownership store](../../api/src/umbod/core/filesystem/stores/access_control.py), [HTTPS request validation](../../api/src/umbod/infrastructure/portable_connectors/https.py), and [archive replay](../../api/src/umbod/core/telemetry/analytics/replay.py)
