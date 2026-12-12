# Portable HTTP connectors

Apply the [portable connector reference](portable-connector.md) first. This SDK feature supports offline HTTP testing in CPython and Monty. It does not open sockets or supply a production runner. Umbod retains these declarations on inactive managed submissions. Admitted public MCP tools can use live HTTPS GET and POST after an administrator binds each target for the pinned revision and publishes the connector. There are no separate method or path permissions.

## Targets and handler context

Declare `http_targets` as a dictionary from a logical target ID to a short description of its purpose, including whether it writes. IDs match `[a-z][a-z0-9_]{0,63}`; declare at most 16 targets with nonblank descriptions up to 256 characters. A target contains no URL, credential, or permission grant. For live access, an administrator enters a public HTTPS origin and chooses no authentication or a Bearer token in the connector's Configuration. Umbod supplies these fields automatically; the author must not define credential fields. The author specifies the relative path and query under the configured origin. Ordinary author-defined fields such as a channel ID do not grant or limit HTTP access.

Every portable tool and configuration check must be async and accept the injected keywords `configuration` and `context: HttpContext`, even without targets. Import `HttpContext` from `umbod_sdk.connectors.http`. Never place `context` or `configuration` in the public tool input schema. Await the context methods in tools. Keep configuration checks independent of HTTP. Draft validation and configuration checks stay offline. The fake transport below is for local tests only.

## Choose the request method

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
- POST is never automatically retried. A transport failure or timeout returns `outcome_unknown`. Cancellation propagates. Neither cancellation nor a response error proves a write was rolled back; verify upstream state before deciding whether to repeat a write.

## Test with the real validation boundary and a fake transport

Use `HttpRequestBoundary` and `RawHttpResponse` from `umbod_sdk.connectors.api.http`. Inject a fake transport that implements async `send(request)` and records requests and returns raw status and body bytes. Pass the authored target declarations to the boundary. The SDK checks target IDs against those declarations; Umbod enforces HTTP configuration and tool eligibility separately. In CPython, give the handler an `HttpContext` using the boundary's `dispatch`.

Assert what the fake recorded, including the POST JSON bytes in `HttpPostRequest.body`. Cover success, unknown targets, malformed paths or request JSON, oversized bodies, request and response schema mismatches, status-only body suppression, and timeout without replay. Invalid requests must never reach the fake. Do not stub `HttpContext` to return already-decoded data: that bypasses the validation these tests are meant to exercise.

## Check Monty parity when needed

Monty is an optional test dependency, not part of the SDK runtime. In its test mount, create a lightweight `umbod_sdk` package: use an empty package initializer, the SDK's `connectors/declaration.py` as `connectors/__init__.py`, and the SDK's `connectors/http.py` and `connectors/_portable_check_result.py` at their usual module paths. Mount that package read-only; do not import the full CPython SDK inside Monty. On the host, enter an `async with` scope using `HttpInvocation` from `umbod_sdk.connectors.api.http_scope`. Expose `invocation.dispatch` through a Monty `ExternalModule`, then construct the sandbox's `HttpContext` with that async callback. Run the same connector and compare its manifest, result, and recorded requests with CPython. Use the invocation scope so cancellation also cancels its outstanding host request.
