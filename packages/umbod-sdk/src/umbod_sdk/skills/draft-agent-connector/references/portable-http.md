# Portable HTTP connectors

Apply the [portable connector reference](portable-connector.md) first. This SDK feature supports offline HTTP testing in CPython and Monty. It does not open sockets or supply a production runner. Umbod retains these declarations on inactive managed submissions. Admitted public MCP tools can use live HTTPS operations after an administrator binds each target for the pinned revision and publishes the connector. There are no separate method or path permissions.

## Targets and handler context

Declare `http_targets` as a dictionary from a logical target ID to a short description of its purpose, including whether it writes. IDs match `[a-z][a-z0-9_]{0,63}`; declare at most 16 targets with nonblank descriptions up to 256 characters. A target contains no URL, credential, or permission grant. For live access, an administrator enters a public HTTPS origin and supplies a token for each declared slot in the connector's Configuration. Targets without a token mapping offer no authentication or Bearer authentication instead. Umbod supplies these fields automatically; the author must not define credential fields. The author specifies the relative path and query under the configured origin. Ordinary author-defined fields such as a channel ID do not grant or limit HTTP access.

Use the injected `context: HttpContext` only in tool handlers. Keep configuration checks offline.

## Declare named operations

Prefer `http_operations` for new connectors. This optional manifest v2 field maps 1–64 operation IDs to contracts. IDs use the target ID syntax. Declaring operations disables raw requests across the entire connector. Operations are shared by all its handlers, not published as separate tools. Review the complete contract before publication.

- Each contract requires `target` (a declared ID), `method`, and `path` (a list of decoded segments). Whole segments in braces name string parameters using the same ID syntax. Repeated placeholders reuse the same value.
- GET, HEAD and DELETE take no body. For a bodyless POST, PUT or PATCH, omit both `request_schema` and `request_encoding` and pass neither body argument. Omit `response_schema` to suppress successful response bodies. HEAD permits neither `response_schema` nor `error_schemas`.
- Each schema is limited to 16 KiB. Objects require `type: object`, `properties` and `additionalProperties: false`; `required` may name declared properties. Arrays require `type: array` and `items`. Scalars require a single JSON type and optionally `enum` or `const`. Other keywords and references are unsupported. The host recursively removes undeclared response fields before validating and returning JSON.
- Optional `query_schema` is a closed object of strings or nonempty string arrays. Arrays produce repeated keys. Without it no query parameters are allowed.
- Await `context.call` with the operation ID, `path` and `query` dictionaries (empty when unused), plus `json_body` or `form_body` for the declared encoding. The host supplies the approved target, method, template and schemas. A handler can combine calls without exposing their individual contracts as tool inputs.

## Choose a request encoding

POST, PUT and PATCH with a `request_schema` require a body. Omit `request_encoding` or set it to `"json"` for `json_body`. For URL-encoded fields, set `"request_encoding": "form"` in the operation and supply a `form_body` dictionary to `context.call`. The handler cannot override the encoding or supply both arguments. Umbod sets the content type and byte length.

A form schema is a closed object whose nonempty field names map to strings or arrays of strings. Use decoded text, not pre-escaped data. Arrays must contain at least one value and produce repeated keys in order. The limit is 64 pairs including repetitions and 1 MiB after UTF-8 form encoding. An empty string sends a blank field. If the schema allows `{}`, it sends zero bytes with `Content-Type: application/x-www-form-urlencoded`, unlike a bodyless write.

For example, the fields `{"title": "Café + tea", "tag": ["a&b", "new"]}` produce `title=Caf%C3%A9+%2B+tea&tag=a%26b&tag=new`. Do not put credentials in form fields; use administrator-managed authentication. Multipart uploads and nested values are not supported. Response projection and write recovery are independent of request encoding.

## Declare request headers

An operation may declare a nonempty `headers` map of up to 16 names. Each value is one of these contracts:

- `{"source": "token", "slot": "api_key"}` — declare the header name (such as `X-API-Key`), never its value. `{"source": "token"}` selects the `default` slot. Only the administrator enters secrets.
- `{"type": "string", "const": ...}` — fixed non-secret value such as an API version. The host supplies it.
- `{"type": "string"}` or a string schema with a nonempty `enum` — required non-secret value such as an idempotency key. Supply only these dynamic entries via `headers` on `context.call`.

Each target supports up to 16 credential slots matching `[a-z][a-z0-9_]{0,63}`. Map each slot to a distinct header and use exactly the same spelling across operations. No operation on that target may use a token header as an ordinary header. Each operation receives only the slots it declares, without a Bearer prefix.

Names are case-insensitive, start with an ASCII letter and contain only letters, digits and hyphens (64 characters maximum). Ordinary values are 1–512 printable ASCII characters without surrounding spaces. Routing, authorization, cookie, framing and other host-managed headers are reserved. Never put credentials in constants, tool inputs, configuration or test fixtures. The offline transport sees `token_headers` as `(slot, header)` pairs sorted by slot and ordinary `headers` pairs, never an administrator token.

## Select error bodies

A named operation may declare `error_schemas`, a map of 1–16 exact status strings to JSON schemas. Each key must contain three ASCII digits from `"400"` through `"599"`. Each schema follows the same shape and 16 KiB limit as `response_schema`. Declare these on the operation, never in handler arguments.

A matching status returns the original `status`, any selected headers and a `json` body, even when successful responses are status-only. The boundary recursively removes undeclared fields before validation. Invalid JSON returns `invalid_response`; a schema mismatch returns `response_contract_mismatch`. Neither failure includes upstream data. Offline transports receive the sorted tuple of integer codes in `HttpRequest.error_statuses`, empty by default.

Check for a boundary error before accessing `status`. Use [business failures and recovery](portable-errors.md) to decide whether to recover or report a failure.

## Select response headers

Declare `response_headers` on a named operation, never on a call. Supply a nonempty list of distinct names chosen from `Link`, `Retry-After`, `ETag`, `Location` and `X-Total-Count`. Names are case-insensitive. Only operations with this declaration get a `headers` dictionary alongside `status` and `body`, including status-only calls, HEAD, 204, 205 and 4xx/5xx responses.

Keys retain the declared spelling. Missing fields are omitted, so the dictionary may be empty. Repeated selected fields and values outside printable ASCII or longer than 4096 characters fail the request. The managed HTTPS transport can reject these before the SDK receives a response. Redirects remain disallowed. Treat returned URLs as untrusted; never follow them directly. In offline tests, inspect `HttpRequest.response_headers` and return the upstream name/value pairs as a tuple in `RawHttpResponse.headers`, preserving duplicates.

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

- A completed result contains `status` and a `body` tagged `json` (with `value`) or `no_content`. Successful status-only calls, 204, 205 and errors without a matching schema (including all raw request errors) never expose an upstream body. Redirects return `redirect_disallowed` and are not followed.
- A failure contains `error`. Request and response schema violations return `request_contract_mismatch` and `response_contract_mismatch` respectively, without leaking the payload. Undeclared targets return `unknown_target` before transport is called. A transport denial, such as missing HTTP authentication settings in Umbod, returns `policy_denied`.
- POST, PUT, PATCH and DELETE are never automatically retried. A transport failure or timeout returns `outcome_unknown`. Cancellation propagates. Neither cancellation nor a response error proves a write was rolled back; verify upstream state before deciding whether to repeat a write.

See [offline testing](portable-testing.md) for transport fixtures and sandbox parity and [examples](portable-examples.md) for a complete named operation.
