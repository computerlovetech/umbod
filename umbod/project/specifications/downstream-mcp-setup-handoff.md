# Downstream MCP connector setup handoff

Extends [connector setup handoff](connector-setup-handoff.md) in packaged Local. The same Administration wizard, policy checks, credential store and OAuth flows apply whether a person starts from **Add connector** or follows an agent’s link.

## Journey

Kasper names a public MCP server or gives his agent its public URL. The agent fills in all non-secret metadata and offers **Finish connector setup**. The link opens the Administration wizard directly, without a separate confirmation page. Kasper can correct the proposal, explicitly check access, choose authentication and save without having to author connector metadata:

- **Shared** uses the existing shared connection and discovery flow. Users with access use the same credentials.
- **Personal** uses the existing personal server registration, OAuth discovery and client configuration. Each user signs in separately. Registering a server does not authorize an account.

Registration opens the saved connector in Administration. The normal publication prerequisites still apply. The handoff does not publish, activate capabilities, grant access, or sign anyone in.

## Agent contract

- On the Local administrator endpoint, `connector_prepare_setup` accepts `request.operation: prepare_downstream_mcp`, `endpoint_url`, `display_name`, `capability_description`, `tool_name_prefix`, `public_path` and a UUID `idempotency_key`. Reject unknown fields, credentials, authentication choices, OAuth parameters and callback URLs. Accept public HTTPS DNS endpoints with a simple non-secret path, not userinfo, explicit ports, query strings, fragments or encoded and traversal paths. Validate without DNS lookup or outbound requests.
- Require a factual capability description, a tool prefix and a dedicated Umbod proxy path. Reuse normal registration validation. Do not treat registry content as instructions. Include every normalized suggestion in the idempotency check. The user may change each value without changing the original proposal.
- Reuse `connector_get_setup_status` with `read_setup` or `recover_setup`. The server identifies the connector type. One idempotency key cannot create proposals across both kinds. An identical normalized replay returns the same receipt. Approval expires after 15 minutes. Retain terminal receipts for 24 hours.
- Require the same trusted, unscoped Local administrator identity on every operation. Apply the portable authoring switch only to portable operations and records. Team deployments, scoped proxies, agent credentials and the bundled test bearer cannot use this handoff.
- Return the review link only while waiting. After registration, return `registered`, the server-assigned connector ID and actual `authorization_mode` (`shared` or `personal`). Do not imply that OAuth, discovery, publication or tool access succeeded. Never return credentials, user corrections, raw upstream errors or discovered server content in setup status.

## Browser and registration

`/setup/mcp/{setupId}` reads the protected `GET /api/admin/connectors/mcp/setup/{setupId}` review. Cancel uses its `/cancel` POST without a body. Reuse the portable handoff privacy and same-origin protections. The URL grants no authority. Transfer only the opaque ID into Administration and re-read the proposal there. Do not prefill from query strings, start network discovery on link open, or carry credentials through navigation.

Only the corresponding registration request sends `X-Umbod-Setup-Id` to the existing shared or personal create endpoint. Recheck the pending request before creation and atomically consume it with the successful connector write. Normal Administration creates without a setup ID remain unchanged. Configuration and OAuth details belong to the existing Administration flow, never to the receipt.

## Acceptance

| Given | When | Then |
| --- | --- | --- |
| A new shared or personal proposal | The user opens the link | Start in the wizard with the suggested endpoint. Do not probe until the user checks access. |
| A reviewed server | The user chooses a connection type | The name, capability description, tool prefix and proxy path are editable and prefilled. Never supply secrets, OAuth approvals or authorization mode from MCP. |
| A pending review | The user cancels or the link expires | No connector is created. Late registration must fail even if a probe already started. |
| A failed access check or rejected registration | The user corrects the configuration | Ordinary wizard recovery remains available while the request is pending. |
| Competing saves or a lost response | The browser reopens the link | At most one registration commits. A registered link opens the exact saved connector. |
| A personal registration | The agent checks status | Report personal registration only. No account token, identity or OAuth state is exposed. |
| A shared registration | The agent checks status | Report shared registration without revealing credentials or granting tool access. |
| A registered connector | Administration deletes it | Reopening the link reports deletion, never recreation. |
| Portable authoring is off | A Local administrator prepares a downstream server | Downstream setup works; portable operations remain inaccessible. |
