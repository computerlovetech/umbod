# Portable HTTP connectors

Apply the [portable connector reference](portable-connector.md) first. This SDK feature supports offline HTTP testing in CPython and Monty. It does not open sockets or supply a production runner. Umbod retains these declarations on inactive managed submissions. Admitted public MCP tools can use live HTTPS operations after an administrator binds each target for the pinned revision and publishes the connector. There are no separate method or path permissions.

## Targets and handler context

Declare `http_targets` as a dictionary from a logical target ID to a short description of its purpose, including whether it writes. IDs match `[a-z][a-z0-9_]{0,63}`; declare at most 16 targets with nonblank descriptions up to 256 characters. A target contains no URL, credential, or permission grant. For live access, an administrator enters a public HTTPS origin and supplies a token for each declared slot in the connector's Configuration. Targets without a token mapping offer no authentication or Bearer authentication instead. Umbod supplies these fields automatically; the author must not define credential fields. The author specifies the relative path and query under the configured origin. Ordinary author-defined fields such as a channel ID do not grant or limit HTTP access.

Every portable tool and configuration check must be async and accept the injected keywords `configuration` and `context: HttpContext`, even without targets. Import `HttpContext` from `umbod_sdk.connectors.http`. Never place `context` or `configuration` in the public tool input schema. Await the context methods in tools. Keep configuration checks independent of HTTP. Draft validation and configuration checks stay offline. The fake transport below is for local tests only.

## Declare named operations

Prefer `http_operations` for new connectors. This optional manifest v2 field maps 1–64 operation IDs to contracts. IDs use the target ID syntax. Declaring operations disables raw requests across the entire connector. Operations are shared by all its handlers, not published as separate tools. Review the complete contract before publication.

- Each contract requires `target` (a declared ID), `method`, and `path` (a list of decoded segments). Whole segments in braces name string parameters using the same ID syntax. Repeated placeholders reuse the same value.
- GET, HEAD and DELETE take no body. For POST, PUT and PATCH, omit `request_schema` for a bodyless operation and omit `json_body` from the call. Declaring `request_schema` makes `json_body` required. Omit `response_schema` for status only; HEAD always requires status only.
- Each schema is limited to 16 KiB. Objects require `type: object`, `properties` and `additionalProperties: false`; `required` may name declared properties. Arrays require `type: array` and `items`. Scalars require a single JSON type and optionally `enum` or `const`. Other keywords and references are unsupported. The host recursively removes undeclared response fields before validating and returning JSON.
- Optional `query_schema` is a closed object of strings or nonempty string arrays. Arrays produce repeated keys. Without it no query parameters are allowed.
- Await `context.call` with the operation ID, `path` and `query` dictionaries (empty when unused), and `json_body` only for JSON writes. The host supplies the approved target, method, template and schemas. A handler can combine calls without exposing their individual contracts as tool inputs.

## Declare request headers

An operation may declare a nonempty `headers` map of up to 16 names. Each value is one of these contracts:

- `{"source": "token", "slot": "api_key"}` — declare the header name (such as `X-API-Key`), never its value. `{"source": "token"}` selects the `default` slot. Only the administrator enters secrets.
- `{"type": "string", "const": ...}` — fixed non-secret value such as an API version. The host supplies it.
- `{"type": "string"}` or a string schema with a nonempty `enum` — required non-secret value such as an idempotency key. Supply only these dynamic entries via `headers` on `context.call`.

Each target supports up to 16 credential slots matching `[a-z][a-z0-9_]{0,63}`. Map each slot to a distinct header and use exactly the same spelling across operations. No operation on that target may use a token header as an ordinary header. Each operation receives only the slots it declares, without a Bearer prefix.

Names are case-insensitive, start with an ASCII letter and contain only letters, digits and hyphens (64 characters maximum). Ordinary values are 1–512 printable ASCII characters without surrounding spaces. Routing, authorization, cookie, framing and other host-managed headers are reserved. Never put credentials in constants, tool inputs, configuration or test fixtures. The offline transport sees `token_headers` as `(slot, header)` pairs sorted by slot and ordinary `headers` pairs, never an administrator token.

## Raw requests without an operation contract

Every call takes the declared target ID, `path` as a list of decoded relative path segments, and `query` as a list of two-string lists. Query entries are ordered, and repeated keys are preserved. Use an empty list when no query is needed. Do not pass a URL, pre-escaped path, headers, or credentials.

| Awaitable method | Additional arguments | Result on success |
|---|---|---|
| `context.request` | `response_schema` | GET status and validated JSON when present |
| `context.request_status` | None | GET status only |
| `context.post` | `json_body`, `request_schema`, `response_schema` | POST status and validated JSON when present |
| `context.post_status` | `json_body`, `request_schema` | POST status only |

Use authoritative API contracts or redacted responses to choose schemas. The HTTP request and response schemas are nonempty JSON Schema Draft 2020-12 dictionaries, capped at 16 KiB each. Use in-document references only; `pattern` and `patternProperties` are unsupported. An upstream `response_schema` is separate from the tool's `output_schema`.

POST accepts structured JSON, not serialized strings containing JSON, raw bytes, or form/multipart data. A JSON string value is valid when its request schema permits a string. The boundary validates the body and limits its encoded UTF-8 size to 1 MiB before it reaches transport.

## Handle results without replaying writes

- A completed result contains `status` and a `body` tagged `json` (with `value`) or `no_content`. Status-only calls, no-content statuses, and 4xx/5xx responses never expose an upstream body. Redirects return `redirect_disallowed` and are not followed.
- A failure contains `error`. Request and response schema violations return `request_contract_mismatch` and `response_contract_mismatch` respectively, without leaking the payload. Undeclared targets return `unknown_target` before transport is called. A transport denial, such as missing HTTP authentication settings in Umbod, returns `policy_denied`.
- POST, PUT, PATCH and DELETE are never automatically retried. A transport failure or timeout returns `outcome_unknown`. Cancellation propagates. Neither cancellation nor a response error proves a write was rolled back; verify upstream state before deciding whether to repeat a write.

## Test with the real validation boundary and a fake transport

Use `HttpRequestBoundary` and `RawHttpResponse` from `umbod_sdk.connectors.api.http`. Inject a fake transport that implements async `send(request)` and records requests and returns raw status and body bytes. Pass the authored target declarations as `targets` and, for named operations, the manifest's `http_operations` as `operations`. The SDK checks target IDs against those declarations; Umbod enforces HTTP configuration and tool eligibility separately. In CPython, give the handler an `HttpContext` using the boundary's `dispatch`.

Assert what the fake recorded, including the JSON write bytes in `HttpJsonRequest.body`. Cover success, unknown targets, malformed paths or request JSON, oversized bodies, request and response schema mismatches, status-only body suppression, and timeout without replay. Invalid requests must never reach the fake. Do not stub `HttpContext` to return already-decoded data: that bypasses the validation these tests are meant to exercise.

## Check Monty parity when needed

Monty is an optional test dependency, not part of the SDK runtime. In its test mount, create a lightweight `umbod_sdk` package: use an empty package initializer, the SDK's `connectors/declaration.py` as `connectors/__init__.py`, and the SDK's `connectors/http.py` and `connectors/_portable_check_result.py` at their usual module paths. Mount that package read-only; do not import the full CPython SDK inside Monty. On the host, enter an `async with` scope using `HttpInvocation` from `umbod_sdk.connectors.api.http_scope`. Expose `invocation.dispatch` through a Monty `ExternalModule`, then construct the sandbox's `HttpContext` with that async callback. Run the same connector and compare its manifest, result, and recorded requests with CPython. Use the invocation scope so cancellation also cancels its outstanding host request.
