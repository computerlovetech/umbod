# Test portable connectors offline

Follow the [SDK setup](portable-connector.md). Save each [example](portable-examples.md) in a separate module. Keep test libraries, fixture loading and network clients outside the connector file.

## Review before running

Treat shared drafts as untrusted. Importing a module in CPython executes its top-level code. Review the exact revision and its imports before running it. Do not run untrusted source on your workstation; use the managed sandbox or a disposable isolated environment without credentials, network access or host files. A fake HTTP transport is not a sandbox.

## Check the public contract

Check that `manifest()` succeeds, is JSON-serializable, and describes the expected tools and schemas. Await the decorated handlers directly with controlled inputs, `configuration`, and `context`. For offline handlers, pass an `HttpContext` with an async `dispatch` callback that fails the test on any request. Verify the configuration result's `valid` flag and any failure feedback. Manifest export does not validate individual invocations. Keep the connector independent of Umbod application internals and installed-plugin dependencies. Never use live credentials in a test.

Confirm that required tool arguments match handler keyword names. Test missing required settings at the schema boundary: Umbod rejects them before invoking the configuration check. Call the check directly with schema-valid values, including business-invalid ones such as a whitespace-only label prefix, and verify the field names in feedback. Assert that successful results satisfy the tool's output schema and that expected failures are [typed failures](portable-errors.md), not error-shaped dictionaries. The administrator draft validator checks the source, manifest and signatures without exercising handlers.

## Test with the real validation boundary and a fake transport

Use `HttpRequestBoundary` and `RawHttpResponse` from `umbod_sdk.connectors.api.http`. Inject a fake transport that implements async `send(request)` and records requests and returns raw status and body bytes. Pass the authored target declarations as `targets` and, for named operations, the manifest's `http_operations` as `operations`. The SDK checks target IDs against those declarations; Umbod enforces HTTP configuration and tool eligibility separately. In CPython, give the handler an `HttpContext` using the boundary's `dispatch`.

Assert what the fake recorded, including the JSON bytes in `HttpJsonRequest.body` or URL-encoded bytes in `HttpFormRequest.body`. Cover success, unknown targets, malformed paths or request JSON, oversized bodies, request and response schema mismatches, status-only body suppression, and timeout without replay. Invalid requests must never reach the fake. Raise `HttpPolicyDenied` only for a request rejected before sending it. Simulate a transport timeout separately and assert that writes are not replayed. Do not stub `HttpContext` to return already-decoded data: that bypasses the validation these tests are meant to exercise.

## Exercise named transfers

For [binary and multipart operations](portable-http.md), test both the handler's JSON and the bytes at the fake transport:

- For a download, check `request.response_mode` is `"binary"`. Set the keyword-only `content_type` on `RawHttpResponse` separately from selected headers. Return non-UTF-8 bytes and verify the Base64 value and byte count. Check a matching type with parameters, missing or wrong types, 204/205 and a declared JSON error.
- Forward a download into a second call. Compare `HttpBinaryRequest.body` with the original bytes and `media_type` with the upload declaration. Check the tool returns only its intended business result.
- Parse `HttpMultipartRequest.body` using its generated `boundary`. Compare ordered repeated UTF-8 fields, filenames, part types and file bytes, not randomized boundary strings. Include framing when testing the byte limit.
- Test empty, exact-limit and oversized transfers, malformed padding, unexpected fields, unsafe filenames, mixed body arguments and too many parts. Assert that rejected uploads never reach the fake.

## Check Monty parity when needed

Monty is an optional test dependency, not part of the SDK runtime. In its test mount, create a lightweight `umbod_sdk` package: use an empty package initializer, the SDK's `connectors/declaration.py` as `connectors/__init__.py`, and the SDK's `connectors/http.py`, `connectors/_portable_check_result.py` and `connectors/_portable_tool_result.py` at their usual module paths. Mount that package read-only; do not import the full CPython SDK inside Monty. On the host, enter an `async with` scope using `HttpInvocation` from `umbod_sdk.connectors.api.http_scope`. Expose `invocation.dispatch` through a Monty `ExternalModule`, then construct the sandbox's `HttpContext` with that async callback. Run the same connector and compare its manifest, result, and recorded requests with CPython. Use the invocation scope so cancellation also cancels its outstanding host request.

A CPython pass alone does not establish sandbox compatibility. For failure cases compare the returned code rather than Python object identity. Validate the exact source revision through the administrator MCP before submission.
