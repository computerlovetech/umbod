# Connector setup handoff

Status: proposed for packaged Local. Browser first; no MCP App required.

## What the user can do

Kasper asks his agent to connect a listings service. The agent submits a portable connector and offers **Finish connector setup**. Kasper opens the link in Umbod, checks the destination, enters a bearer token if required, and chooses **Save connection**. Back in the conversation, the agent can confirm that the selected target is configured without asking Kasper to paste a credential into chat.

The first release covers **one unconfigured HTTP target per link** on an unpublished, submitted portable connector. Other targets require their own reviews. Existing configuration, credential rotation and removal stay in Administration. Saving does not publish, activate tools, change permissions, contact the service, or prove that a credential works. For shared and personal MCP servers, see [downstream MCP setup](downstream-mcp-setup-handoff.md). OpenAPI import and embedded MCP Apps are separate work.

## Agent contract

Use the administrator operation contract on the existing Local MCP endpoint. Accept one closed `request` object with a required `operation` discriminator and only the fields for that operation. Return the selected `operation` and a typed `result` containing the setup status. Keep preparation separate from read-only inspection. New connector types add typed preparation operations and handlers, not arbitrary fields or new tool names. Do not advertise operations without implementations.

| Tool | `request.operation` | Other required request fields |
| --- | --- | --- |
| `connector_prepare_setup` | `prepare_portable_http` | Managed `connector_id`, `expected_active_revision_id`, declared `target_id`, `origin`, `authentication_type` (`none` or `bearer`), optional `configuration`, `idempotency_key` |
| `connector_get_setup_status` | `read_setup` | `setup_id` |
| `connector_get_setup_status` | `recover_setup` | Original `idempotency_key` |

All three return `result.setup_id`, `result.expires_at` and `result.status`. Pending requests include `review_url`; `needs_attention` includes a safe `reason` and `next_action`. Reject unknown operations, mixed identifiers and fields outside `request`.

- Make the managed connector ID, active revision ID and eligible target IDs discoverable from submission or a follow-up read. Do not equate the latest draft head or a historical submission receipt with the current active revision. Check the live pin when preparing and saving.
- Use the existing verified, unscoped Local administrator authoring rules, including the authoring switch. No bundled test bearer, scoped proxy or agent credential fallback. Recheck authorization on every operation. Bind requests to the instance and initiating principal, not a particular browser session. Only that principal can review, cancel, save or check status. Resolve the common Local identity through trusted authentication, never an input email or user ID.
- Accept only the listed fields. Validate against existing target and public HTTPS origin rules. No credentials, port, path, query, fragment, arbitrary form fields, display markup, redirect URL or callback. Do not echo rejected input. The agent must present Umbod's returned link unchanged and never request a token in chat.
- Accept partial non-secret configuration suggestions only for an unconfigured connector. Check each supplied string against the pinned field name, length and choices before recording the review. Include values in the fingerprint independently of property order. Never return suggestions or user corrections in MCP status.
- Construct the absolute review URL from the configured **workspace** origin and `/setup/<opaque-id>`, not the MCP port, request Host header or agent input. Generate an unguessable ID. The URL locates a request; it grants no access. Keep the proposal server-side. Do not log full review URLs.
- Repeating a prepare request with the same principal, key and normalized inputs returns the same request without extending its expiry. Reject reuse with different inputs. If the prepare response is lost, inspect status by the original key first. If no record exists and fewer than 15 minutes have elapsed since the first attempt, retry with the same key and identical inputs. Never retry while the read outcome is unknown. After 15 minutes inspect the connector and ask before starting a new request with a fresh key. Return essential guidance in ordinary tool content as well as validated structured results, following ADR-014 and ADR-015.

## Browser experience

Open a focused, directly addressable page in the existing workspace. Resolve administrator access before rendering protected details. Loading, link previews, refresh and closing the tab never save or consume the request.

1. Show the connector name and ID, revision, target name and declared purpose. Treat connector-authored text as untrusted plain text. Show the full canonical destination prominently, without truncation, next to the authentication choice. Identify it as an agent proposal, not a verified service.
2. Prefill the destination and authentication type. If settings have not been saved, show every declared setting with editable suggestions and the same controls as Administration. Never load existing values into a setup link. Let the user correct either before saving. For bearer authentication show an empty, required write-only field and the exact destination that will receive the token. Clear the token on any destination or authentication change. For no authentication render no secret field. Both modes require explicit approval.
3. Offer **Save connection** and **Cancel setup**. While saving, prevent duplicate submissions. On confirmed success, including recovery and reopening a saved link, replace the setup history entry with the configured connector in Administration. Use only the protected ready response’s `connector_id` and the workspace route builder. Do not accept a redirect URL, publish the connector, call the agent or request the destination. On cancellation discard the proposal for use and clear the draft. Closing without cancelling leaves it pending until expiry.
4. On validation failure, show safe field errors. On an uncertain save, clear the token and re-read status before offering another attempt. Never silently retry a credential write. If the request is no longer actionable, replace the form with its outcome and the next available action.

The browser posts only to Umbod using the existing administrator boundary and same-origin protections. Bind the write to the reviewed request; do not allow the browser to substitute another connector, revision or target. Keep the token only in transient browser input state and the protected save request until encrypted by the existing HTTP authentication service. Clear input state on submission, cancellation, disposal, expiry or access loss. No secrets in prefill storage, URLs, handoff records, browser persistence, MCP messages or metadata, errors, traces, analytics or audit payloads. Serve review data without caching or referrer leakage.

Local mode trusts local processes and uses a simulated administrator. This flow keeps credentials out of the MCP conversation; it is not isolation from other software running on the workstation or proof that a human operated the browser.

## What the agent can conclude

| Status | Meaning | Next action |
| --- | --- | --- |
| `waiting_for_user` | A valid request awaits explicit review. | Give the user the link. Check again when they return; do not poll continuously. |
| `ready` | This request saved the target and that exact binding is still current. | Continue with any remaining setup. Do not claim the connector is published or tested. |
| `needs_attention` | `cancelled`, `expired`, `revision_changed`, `binding_changed`, or `connector_unavailable`. | Stop on cancellation. Otherwise inspect current state before proposing a new setup. Never overwrite an existing binding. |

A corrected origin is the user's decision. Status confirms the saved binding, not that the proposal was accepted unchanged. Do not return credentials or user-entered values. Missing and unauthorized requests must be indistinguishable. A temporary storage failure is a retryable read error, not cancellation or readiness.

Browser and MCP reads apply the same checks. After authorization, preserve a recorded cancellation or invalidation. For pending requests, check in order: expiry, missing or published connector (`connector_unavailable`), changed revision, then changed binding. The first matching reason ends the request. For saved receipts, publication and the approval deadline no longer matter; check connector existence, revision and binding in that order. Publication alone does not invalidate `ready`.

Proposed defaults: 15 minutes to approve, then keep terminal receipts and idempotency records for 24 hours after completion or expiry. Enforce expiry on the server even if cleanup has not run. After cleanup return unavailable. A completed approval cannot be reused. Reopening its link shows status only.

For a connector without saved configuration, validate the full browser submission against the pinned schema and run the normal offline configuration check before approval. Fieldless connectors use `{}`. Do not hold a write transaction during sandbox execution. A rejected or unavailable check must leave the request pending and save neither configuration nor credentials. On success, atomically initialize the checked configuration and readiness alongside the binding and receipt. Preserve existing settings, including concurrent administrator edits. Do not accept nonempty configuration input after a competing save. Reopening the link then offers only the target. When the last target is saved and all other prerequisites are met, the redirected connector must offer **Publish** without a second save.

At save time recheck eligibility, expiry, unpublished state, pinned revision, declared target and unchanged absence of a binding. Capture a per-target change marker at preparation and compare it atomically at save. Advance it on every binding write, including administration changes and removals, so adding and then removing a binding invalidates the old link. Saving the encrypted binding and consuming the request must have one durable outcome; concurrent approvals, cancellation or retries cannot overwrite a winner. Track binding identity/version without using the credential as an identifier. A later replacement or removal invalidates `ready`, even if the replacement has the same visible origin. Never infer success just because some binding exists.

## Reuse without an MCP App dependency

| Boundary | Owns | Must not depend on |
| --- | --- | --- |
| Setup service | Typed proposal, identity, lifetime, eligibility, transitions and safe status | Browser navigation, MCP protocol, Svelte |
| Review and status presentation | Connector identity, target, destination, authentication label, progress and accessible outcomes | Secrets, workspace routing, REST clients, MCP host APIs |
| Browser composition | Loading the route, editable proposal, write-only field, save/cancel actions, reconciliation and clearing sensitive state | MCP client capabilities or an embedded host |
| Future MCP App composition | Reuse the non-secret review and progress views; offer the same browser link for credential entry | Browser session sharing, token input or passing secrets through the host bridge |

Adapt the existing `PortableConnectorHttpAuthentication.svelte` editor and `PortableHttpAuthenticationState` rather than duplicating validation or importing the entire administration wizard. Share field rendering and domain rules where the two browser flows agree. Keep removal, replacement and stored-token behavior in administration. Pass narrow, non-secret view data to shared presenters; supply controls through composition rather than host flags. A future host can display a read-only summary and progress without constructing a credential form. Do not implement an MCP App bridge, generic form schema, or arbitrary URL-to-field mapping in this release.

## Acceptance scenarios

| Given | When | Then |
| --- | --- | --- |
| Fresh packaged Local, non-default ports, authorized agent and submitted listings connector | The agent prepares a bearer target and the user opens the link | The actual workspace serves a prefilled review with an empty token; no binding, publication, grant or upstream call occurs. |
| A pending review | The user changes the origin after entering a token | The token clears and saving requires a new one. Only the displayed, approved origin is bound. |
| A public listings API | The user approves `none` | No token is requested; the requesting agent sees `ready` for this target only. |
| A bearer setup | The user saves a unique test token | The existing protected store persists it. The token is absent from every read response, MCP result, URL, log and browser storage inspection. |
| A tampered link, wrong principal, disabled authoring or revoked access | A client reads or attempts approval | No protected details or write; already rendered secrets are cleared on learning of access loss. |
| An expired or cancelled request, published connector, changed revision or competing administration save | A previously opened tab submits | The request cannot change configuration. The user receives a safe next step. |
| Two open tabs or two pending links for the same target | Both submit or one cancels the same request during save | Only one outcome wins per request and at most one binding is created. Replays never replace it. |
| The save committed but the browser lost the response | The user reloads and the agent checks status | Both see the saved outcome without a second write. A subsequent binding replacement invalidates readiness. |
| A host without MCP Apps | The user completes review in a normal browser | The same MCP conversation can query the result without a callback, host extension or agent restart. |
| Only a non-secret review model is available | The summary and status are rendered in a narrow test container outside the workspace | The destination stays readable; no navigation, HTTP client, host SDK or secret field is required. |

## Delivery order

1. Prove the full no-auth path using the Local OAuth client, a submitted connector, a real browser review and a status read. Verify the connector remains unpublished.
2. Add bearer entry, redaction checks, competing edits, expiry and recovery tests. Verify normal administration still supports rotation and removal.
3. Separately prove the listings journey through publication, activation, grants, rediscovery and a real request. Only that final call demonstrates a working service.
