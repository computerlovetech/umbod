# Test SDK connectors offline

Follow the [SDK setup](sdk-connector.md). Save each [example](sdk-examples.md) in a separate module. Keep test libraries, fixture loading and network clients outside the connector file.

## Review before running

Treat shared drafts as untrusted. Importing a module in CPython executes its top-level code. Review the exact revision and its imports before running it. Do not run untrusted source on your workstation; use the managed sandbox or a disposable isolated environment without credentials, network access or host files. A fake HTTP transport is not a sandbox.

## Validate a project or unpacked distribution

Run the host CLI from a separate working tree, using absolute POSIX paths outside Python import paths. Choose exactly one input: `umbod connectors validate-sources --project PATH` for the Hatchling project or `umbod connectors validate-sources --dist-info PATH` for one unpacked `.dist-info` directory outside Python import paths. The project descriptor is `umbod-sources.json`; the installed descriptor is `extra_metadata/umbod-sources.json` inside `.dist-info`. Compare the SDK version, per-directory digest, validation profile and manifest version. Only offline Monty loads connector source. Validation does not run handlers, install dependencies, activate capabilities or prove connectivity.

For an installed SDK connector, report the exact directory and digest to the operator. Keep the name, directory and declared connector ID stable for updates. Operators select read-only data outside Python import paths with `UMBOD_INSTALLED_CONNECTORS`. Selection does not approve a revision. Do not install dependencies or change deployment settings. Both installed and MCP-authored revisions require separate activation and individual grants for each new capability.

Compare the source digest for the exact entry, helper names and contents, and assets. Exercise lazy imports and asset reads in handlers separately; validation does not call them.

## Check the public contract

Check that `manifest()` succeeds, is JSON-serializable, and describes the expected tools and schemas. Call trusted handlers directly with controlled inputs and only the hidden keywords they declare. Await a returned coroutine once. For offline handlers requesting context, pass an `HttpContext` with an async `dispatch` callback that fails the test on any request. Verify the configuration result's `valid` flag and any failure feedback, or exact boolean identity. Test omitted arguments separately from explicit null, false, zero and blank values. Manifest export does not validate individual invocations. Keep the connector independent of Umbod application internals and third-party dependencies. Never use live credentials in a test.

Confirm that required tool arguments match handler keyword names. Test missing required settings at the schema boundary: Umbod rejects them before invoking the configuration check. Call the check directly with schema-valid values, including business-invalid ones such as a whitespace-only label prefix, and verify the field names in feedback. Assert that successful results satisfy the tool's output schema and that expected failures are [typed failures](sdk-errors.md), not error-shaped dictionaries. The administrator draft validator checks the source, manifest and signatures without exercising handlers.

## Exercise v3 separately from draft validation

Compare CPython and Monty manifests and results by capability kind. In a prepared sandbox, render prompts by name and read resources by URI. Check text and JSON results respectively, and reject extra arguments and ambiguous routes. Exercise interactive files through the upload path with a validated `UploadedFile`, never ordinary tool arguments. Check metadata, exact bytes and the configured size limit (10 MiB by default).

Assert zero requests during validation, preparation and configuration checks. For a declared connection test, use a fake transport and explicit host authorization matching the source, manifest, operation and target. Expect no requests with missing or stale authorization and one fixed GET with valid approval. Test failure and timeout without retries. Test prompt and resource handlers offline and verify that unapproved GETs and writes fail, including calls through shared helpers.

## Test with the real validation boundary and a fake transport

Use `HttpRequestBoundary` and `RawHttpResponse` from `umbod_sdk.connectors.api.http`. Inject a fake transport that implements async `send(request)` and records requests and returns raw status and body bytes. Pass the authored target declarations as `targets` and, for named operations, the manifest's `http_operations` as `operations`. The SDK checks target IDs against those declarations; Umbod enforces HTTP configuration and tool eligibility separately. In CPython, give the handler an `HttpContext` using the boundary's `dispatch`.

Assert what the fake recorded, including the JSON bytes in `HttpJsonRequest.body` or URL-encoded bytes in `HttpFormRequest.body`. Cover success, unknown targets, malformed paths or request JSON, oversized bodies, request and response schema mismatches, status-only body suppression, and timeout without replay. Invalid requests must never reach the fake. Raise `HttpPolicyDenied` only for a request rejected before sending it. Simulate a transport timeout separately and assert that writes are not replayed. Do not stub `HttpContext` to return already-decoded data: that bypasses the validation these tests are meant to exercise.

## Exercise named transfers

For [binary and multipart operations](sdk-http.md), test both the handler's JSON and the bytes at the fake transport:

- For a download, check `request.response_mode` is `"binary"`. Set the keyword-only `content_type` on `RawHttpResponse` separately from selected headers. Return non-UTF-8 bytes and verify the Base64 value and byte count. Check a matching type with parameters, missing or wrong types, 204/205 and a declared JSON error.
- Forward a download into a second call. Compare `HttpBinaryRequest.body` with the original bytes and `media_type` with the upload declaration. Check the tool returns only its intended business result.
- Parse `HttpMultipartRequest.body` using its generated `boundary`. Compare ordered repeated UTF-8 fields, filenames, part types and file bytes, not randomized boundary strings. Include framing when testing the byte limit.
- Test empty, exact-limit and oversized transfers, malformed padding, unexpected fields, unsafe filenames, mixed body arguments and too many parts. Assert that rejected uploads never reach the fake.

## Check Monty parity when needed

Use the host's sandbox test harness for verified signature extraction, SDK mounting and dispatch. Compare the same declarations, handler outcomes and recorded requests with trusted CPython tests. Test both direct and gateway discovery: successful structured data must match the advertised result envelope; errors must not expose raw exceptions or argument values. Verify that a timeout never causes a second send.

A CPython pass alone does not establish sandbox compatibility. For failure cases compare the returned code rather than Python object identity. Validate the exact source revision through administrator MCP before submission.
