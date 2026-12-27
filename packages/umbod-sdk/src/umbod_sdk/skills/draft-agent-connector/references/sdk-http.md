# SDK HTTP connectors

Apply the [SDK connector reference](sdk-connector.md) first. This SDK feature supports offline HTTP testing in CPython and Monty. It does not open sockets or supply a production runner. Umbod retains these declarations for both installed and MCP-authored revisions before publication. Admitted public MCP tools can use live HTTPS operations after an administrator binds each target for the pinned revision and publishes the connector. Tool grants do not authorize network access for prompts or resources.

## Targets and handler context

Declare `http_targets` as a dictionary of up to 16 logical target IDs matching `[a-z][a-z0-9_]{0,63}`. Each value is a description string or an object with these fields:

- `description` (required): a nonblank description of up to 256 characters, including whether the target writes.
- `authentication` (optional): `"none"` requires unauthenticated access, `"bearer"` requires a Bearer token, and `"oauth2"` requires OAuth 2.0. Omission leaves authentication unspecified, as does a description string. Omit this field when operations declare custom token headers.
- `scopes` (optional, only with `"oauth2"`): a list of up to 32 unique, case-sensitive scopes. Each is 1–128 ASCII characters matching `[A-Za-z0-9._:/-]+`. Umbod sorts scopes before pinning them.

Use `"bearer"` when the API simply needs a Bearer token: administrators can supply one directly or select OAuth 2.0 client credentials. Use `"oauth2"` when the client credentials grant is mandatory. Umbod supports HTTP Basic client authentication at the token endpoint. List required scopes only; the administrator approves the requested set. Do not write a token operation or refresh loop. The host acquires tokens without replaying business requests.

A declaration does not grant access. Only the administrator approves the public HTTPS origin and OAuth token URL and supplies credentials, including a token for each custom slot. Never declare an endpoint, credential, or credential configuration field. Specify only relative paths and queries under the configured origin. Ordinary configuration fields such as a channel ID do not grant or limit HTTP access.

Keep configuration checks offline. In prompts and resources, including shared helpers, use only `context.call` for a declared side-effect-free GET. Raw requests, writes and redirects are not permitted. The operator must independently approve the exact bundle digest, operation ID, target and bound HTTPS origin. A GET declaration alone grants nothing.

## Connection tests in v3

`connection_test` names an operation containing just `target`, `method` set to GET and a fixed `path` without substitutions. This selects v3. Named-header token targets are ineligible. Only an administrator can initiate a test of the saved binding in the workspace, including before publication. This does not grant prompt or resource access. Validation, preparation and configuration checks never probe. An explicit host test needs both the approved HTTP binding and authorization matching the source, manifest, operation and target. The host sends at most one request, without a guest callback or retries. Only a 2xx response succeeds; no response body reaches the connector.

## Declare named operations

Prefer `http_operations` for new connectors. This optional field in both manifest versions maps 1–64 operation IDs to contracts. IDs use the target ID syntax. Declaring operations disables raw requests across the entire connector. All tools can call those operations; prompts and resources can use only the operator-approved subset. Operations are not published as separate tools. Review the complete contract before publication.

- Each contract requires `target` (a declared ID), `method`, and `path` (a list of decoded segments). Whole segments in braces name string parameters using the same ID syntax. Repeated placeholders reuse the same value.
- GET, HEAD and DELETE take no body. For a bodyless POST, PUT or PATCH, omit both `request_schema` and `request_encoding` and pass no body argument. Omit both `response_schema` and `response_media_type` to suppress successful response bodies. HEAD permits neither success nor error body declarations.
- Each schema is limited to 16 KiB. Objects require `type: object`, `properties` and `additionalProperties: false`; `required` may name declared properties. Arrays require `type: array` and `items`. Scalars require a single JSON type and optionally `enum` or `const`. Other keywords and references are unsupported. The host recursively removes undeclared response fields before validating and returning JSON.
- Optional `query_schema` is a closed object of strings or nonempty string arrays. Arrays produce repeated keys. Without it no query parameters are allowed.
- Await `context.call` with the operation ID, `path` and `query` dictionaries (empty when unused), plus only the body argument for the declared encoding, if any. The host supplies the approved target, method, template and schemas. A handler can combine calls without exposing their individual contracts as tool inputs.

## Choose a request encoding

For JSON and URL-encoded POST, PUT and PATCH, declare `request_schema` and supply a matching body. Omit `request_encoding` or set it to `"json"` for `json_body`. For URL-encoded fields, set `"request_encoding": "form"` in the operation and supply a `form_body` dictionary to `context.call`. The handler cannot override the encoding or supply both arguments. Umbod sets the content type and byte length.

A form schema is a closed object whose nonempty field names map to strings or arrays of strings. Use decoded text, not pre-escaped data. Arrays must contain at least one value and produce repeated keys in order. The limit is 64 pairs including repetitions and 1 MiB after UTF-8 form encoding. An empty string sends a blank field. If the schema allows `{}`, it sends zero bytes with `Content-Type: application/x-www-form-urlencoded`, unlike a bodyless write.

For example, the fields `{"title": "Café + tea", "tag": ["a&b", "new"]}` produce `title=Caf%C3%A9+%2B+tea&tag=a%26b&tag=new`. Do not put credentials in form fields; use administrator-managed authentication. URL-encoded forms cannot contain files or nested values. Response projection and write recovery are independent of request encoding.

## Transfer bytes with named operations

Use these contracts inside an ordinary business tool. These HTTP transfers use JSON across the sandbox boundary, not the separate v3 interactive file input. The handler can forward bytes without returning them to the caller. If callers need the data, declare the Base64 string in the tool's input or output schema. MCP returns ordinary tool JSON in text and `structuredContent.result`, not an attachment. Allow for Base64 expansion and other fields within the 2 MiB SDK JSON limit. There is no Umbod filesystem, storage handle, streaming API or URL to follow.

### Download and forward

On any non-HEAD operation, declare `"response_media_type": "application/pdf"` instead of `response_schema`. This choice is independent of the request encoding. A successful response with bytes `00 01 FF` yields `{"kind":"binary","value":"AAH/","media_type":"application/pdf","size":3}` in `body`. Size counts bytes, not Base64 characters. No response filename is supplied.

Check for `error`, then check the status and body kind. A body-bearing success requires exactly one matching Content-Type. Comparison ignores case and valid parameters. A missing, duplicate or wrong type returns `response_contract_mismatch` without the data. A 204 or 205 still returns `no_content`; declared HTTP errors still use projected JSON, never binary.

For a POST, PUT or PATCH upload, declare `"request_encoding": "binary"` and `"request_media_type": "application/pdf"`, without `request_schema` or `file_fields`. Pass the downloaded body's `value` directly as `binary_body` on the second call. Do not encode it again. The host sends the decoded bytes with the declared type and actual length.

### Upload files with text fields

For a multipart POST, PUT or PATCH, declare `"request_encoding": "multipart"` and `"file_fields": {"document":"application/pdf"}`, without `request_media_type`. Declare 1–16 distinct file fields, each requiring exactly one file. An optional closed form `request_schema` describes only text fields. File field names and text field names must not overlap.

With `tag` declared as an array of strings, pass this object as `multipart_body`:

```json
{
  "fields": {"tag": ["a", "b"]},
  "files": {"document": {"filename": "a.pdf", "base64": "AAH/"}}
}
```

Use the downloaded body's `value` for a file's `base64` when forwarding. Supply exactly `fields` and `files`, and exactly `filename` and `base64` per file. Without a text schema pass `"fields": {}`. The host sends UTF-8 text parts first, repeating array entries in order, then raw file bytes. It builds the multipart/form-data boundary, part headers, framing and Content-Length. Handlers cannot override these or add undeclared fields.

### Transfer limits

- Use standard canonical Base64 with required padding, no whitespace or URL-safe alphabet. The empty string represents zero bytes.
- The limit is 1 MiB for a download or decoded binary upload. For multipart it is 1 MiB for the **entire encoded HTTP body**, including text, headers and boundaries, and 64 parts including repeated fields and files.
- Multipart field names must match `[A-Za-z0-9_][A-Za-z0-9_.\[\]-]{0,127}`; filenames must match `[A-Za-z0-9_][A-Za-z0-9_. -]{0,127}`. Supply a filename, not a path.
- Declare literal lowercase `type/subtype` values. Each component must match `[a-z0-9][a-z0-9!#$&^_.+-]{0,62}`. No multipart types, wildcards or parameters. Use `application/octet-stream` for generic bytes. A media type does not verify the file contents.
- Never mix body arguments. Invalid transfer shapes, unsafe metadata and malformed Base64 return `invalid_request`; oversized uploads return `limit_exceeded` before transport. Never log payloads.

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

Check for a boundary error before accessing `status`. Use [business failures and recovery](sdk-errors.md) to decide whether to recover or report a failure.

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

- A completed result contains `status` and a `body` tagged `json` (with `value`), `binary` (with `value`, `media_type` and `size`) or `no_content`. Successful status-only calls, 204, 205 and errors without a matching schema (including all raw request errors) never expose an upstream body. Redirects return `redirect_disallowed` and are not followed.
- A failure contains `error`. Request and response schema violations return `request_contract_mismatch` and `response_contract_mismatch` respectively, without leaking the payload. Undeclared targets return `unknown_target` before transport is called. A transport denial, such as missing HTTP authentication settings in Umbod, returns `policy_denied`.
- POST, PUT, PATCH and DELETE are never automatically retried. A transport failure or timeout returns `outcome_unknown`. Cancellation propagates. Neither cancellation nor a response error proves a write was rolled back; verify upstream state before deciding whether to repeat a write.

See [offline testing](sdk-testing.md) for transport fixtures and sandbox parity and [examples](sdk-examples.md) for a complete named operation.
