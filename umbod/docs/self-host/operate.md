---
description: Day-two tasks for a self-hosted Umbod, such as scheduled cleanup, backup, upgrades, administrator MCP, ports, and limits.
---

# Operate

Day-two tasks for a self-hosted installation. Commands assume the `umbod` namespace and release name from [Install for a team](install.md).

## Configure MCP tool discovery

Set the [tool exposure](../use/connectors.md#choose-how-agents-find-tools) default with `UMBOD_TOOL_EXPOSURE_DEFAULT_MODE` for both API and MCP processes. Docker Compose reads this variable from the environment or `.env`. In Helm, set `config.toolExposure.defaultMode`. Choose `direct` (default), `deferred` or `code_mode`, then redeploy both services.

This setting replaces previous per-provider defaults for built-in tools and connectors. Explicit group, user and agent overrides are preserved. Edit them under **Access → Permissions → Tool exposure** without restarting. Connectors with file upload tools always use Direct.

### Keep notification streams open

FastMCP handles [modern and legacy MCP clients](../reference/built-in-tools.md#receiving-list-changes) on the same endpoint. Configure proxies to stream responses without buffering and allow long-lived requests. Modern clients subscribe over POST. Legacy clients use a GET stream tied to the worker that created their session. If that worker restarts, the client must initialize a new session.

With one replica, Helm uses FastMCP’s default session handling. In the isolated multi-replica test profile, Helm automatically forces stateless HTTP so requests can reach any worker. Legacy clients must then refresh lists explicitly. Modern subscriptions still work. Change the replica count through Helm, not `kubectl scale`, so the transport setting changes with it.

## Schedule cleanup

Umbod does not delete expired data on its own. Run `umbod cleanup` every hour against the live database:

```bash
kubectl -n umbod exec deploy/umbod-core -c api -- umbod cleanup
```

Run it from your scheduler of choice. Do not let runs overlap, and alert when a run fails or is missed.

| Job | Deletes |
| --- | --- |
| Usage retention | Usage events older than `UMBOD_PERSONAL_USAGE_RETENTION_DAYS` (default 90) |
| Diagnostics retention | Diagnostic reports after 30 days and their receipts after 60 days |

Cleanup does not remove telemetry logs, file contents, or incomplete S3 uploads.

**Check:** the command exits with status `0`. A nonzero status means at least one job failed. Run it again: repeating cleanup is safe.

Each job has 5 seconds by default. Raise `UMBOD_CLEANUP_JOB_TIMEOUT_SECONDS` (up to 3600) if jobs time out.

## Back up and upgrade

Umbod keeps its state in two places. Back them up together, because one is useless without the other:

| State | Where |
| --- | --- |
| Application database (names, permissions, connector settings) | External PostgreSQL or the SQLite file on the volume at `/app/data` |
| File contents | The data volume or your [S3 bucket](s3.md) |

To switch between standalone and cluster modes, follow the upgrade steps below and change only `deploymentMode`. Both modes must use the same PostgreSQL database, schema, Secret reference and S3 location (bucket, region, endpoint and prefix). Do not repoint the Secret. For local files, [copy and verify the contents](s3.md#migrate-existing-files) and enable S3 while still in standalone mode. Switching from SQLite requires a separate data migration; changing modes does not copy data.

To upgrade:

1. Schedule downtime. Stop scheduled writers and scale the core to zero. Wait for its Pods to disappear, then back up the database and file contents together. For the default installation:

    ```bash
    kubectl -n umbod scale deployment/umbod-core --replicas=0
    kubectl -n umbod wait --for=delete pod -l app.kubernetes.io/instance=umbod,app.kubernetes.io/component=core --timeout=2m
    ```

2. Rerun the `helm upgrade --install` command from [Install](install.md#4-install) with the new `--version`. Keep the same secret and use the updated values file.
3. Helm waits for the migration Job before updating the core. The new Pod also checks the schema with its migration init container before starting API and MCP. Rerun the [checks](install.md#5-check).

If the Job fails, leave the core stopped and inspect `kubectl -n umbod logs job/umbod-migrate`. For an init container failure, use `kubectl -n umbod logs deployment/umbod-core -c migrate-database`. Resolve the cause and retry the upgrade. Allow enough time for large indexes with Helm's `--timeout`. Do not automatically roll back to an older image: Helm cannot reverse database changes.

### Breaking change: personal MCP tool access

Personal MCP tools are denied by default. Upgrading preserves explicit approvals, activation settings and group grants. Past use, discovery and connector access alone no longer make a tool available. Upgrade all MCP workers before relying on the new checks.

1. Grant personal connector access explicitly to the groups whose members may connect. A tool grant alone does not let someone connect.
2. If no tools appear for review, have an eligible user connect and discover tools. They do not need tool permissions for this step.
3. Activate the contract you want to allow for each tool, then grant that tool to the groups that may use it. Activation does not grant access to every connected user.
4. Check with a connected user that only permitted tools appear. Their enabled, authorized connection must supply the active contract. If two users have different revisions of the same tool, activating one revision replaces the other without changing group permissions.

### Application database migrations

Standalone servers default to file-backed SQLite. The in-memory adapter is for tests only; API and MCP servers reject `UMBOD_CONNECTOR_STORE=inmemory` and temporary SQLite databases.

Use the **target release** with the same environment, working directory, database credentials and storage mounts as the services. Rehearse on a copy and take a backup before changing the live database. Stop old writers before upgrading; the migration lock does not make different application versions compatible.

- `umbod migrate status` reads applied and pending revisions without creating the database or migration history. It checks revision history, not every table or stored value.
- `umbod migrate status --check` exits with code 3 when revisions are pending and 0 when current.
- `umbod migrate apply` applies pending revisions and checks the application schema. It reports only revisions committed by that invocation. Rerun the status check before starting services.

These commands use persistent SQLite or PostgreSQL. Exit code 2 indicates invalid configuration or usage; 1 indicates an operation failure. API and MCP startup still apply pending revisions automatically. The CLI does not move data between backends, migrate analytics or run application reconciliation.

Revision 1 establishes the baseline for new and supported unversioned databases. Revision 2 indexes directory lookups without rewriting file records. SQLite indexes parent and name together. PostgreSQL uses a hash index on the parent ID so long filenames cannot exceed the index entry size limit. Building the index can block writes; allow time and disk space for the build before restarting services. Newer or divergent histories block migration. Do not edit migration history to bypass a failure. There is no downgrade command; restore the backup to roll back.

**Revision 7 requires a coordinated upgrade.** Drain all old API and MCP workers before migrating SQLite or PostgreSQL. Do not mix revision 6 and 7 writers. Revision 7 renames the connector deletion review table to `administrator_action_reviews` and its lookup column to `target_key`. Existing connector review IDs, deadlines and receipts survive. Old group prompts without a stored review cannot resume; check the group and start a fresh review if still needed.

Deploy the matching API, MCP, workspace and standalone review assets together before reopening traffic. Both standalone bundles must include `<meta name="umbod-action-review-v5" content="enabled" />`. Earlier receipts remain readable. Old skill source and mapping reset prompts without a stored review cannot resume. Inspect current state before requesting fresh approval. Replace direct group, namespace and skill source DELETE requests with [deletion reviews](../reference/rest-api.md#group-shared-namespace-and-skill-source-deletion).

Replace mapping reset PATCH requests with [action reviews](../reference/rest-api.md#provider-group-mappings). Drain all old workers before enabling writes. New workers read legacy mapping arrays, but every save writes a versioned object incompatible with array-only readers and writers.

Do not keep old writers serving traffic: they can bypass [SDK configuration review](../reference/rest-api.md#sdk-connector-configuration) through configuration PUT. Supply the same centrally managed `UMBOD_ROOT_SECRET` to every worker so each derives the same approval key. Without that key, workspace configuration reviews cannot be prepared or approved. Status checks and cancellation remain available.

Complete or cancel pending SDK setup reviews before upgrading. An older review without the required configuration snapshot cannot authorize a save. Inspect the connector after deployment and request a new review if changes are still needed. Do not reset storage or delete saved configurations.

**Revision 10 upgrades SDK connector identities.** Stop all writers and deploy matching API, MCP and workspace versions together. Keep the existing database and root secret. The migration preserves connector UUIDs, revisions, settings, credentials, capability grants and the authoring preference. If migration reports conflicting identities, keep writers stopped and resolve the conflict before retrying. Do not edit migration history or reset the database.

Refresh MCP discovery and update clients to use the returned tool names and `sdk:<uuid>` references. Use the [current REST paths](../reference/rest-api.md#sdk-connector-inventory) and reinstall the [agent skills](../use/connect-agents.md) where applicable. Completed review receipts remain readable. Inspect saved state and prepare a fresh review if an earlier approval no longer matches.

**Revision 11 adds MCP webhook storage.** SQLite and PostgreSQL add `messaging_webhooks` and an expiry index. Keep `UMBOD_ROOT_SECRET` stable across restarts and replicas: the server derives the webhook encryption key from the approval state key. Replacing the secret prevents decryption of existing subscriptions. Expired records are ignored on read and cleaned up in batches on writes. See [webhook delivery](../reference/built-in-tools.md#webhook-delivery) for receiver requirements and recovery.

### Replacing executable connectors

Before upgrading, inventory the connectors, settings, destinations, group assignments and callers you still need. Back up the database and root secret. Stop old workers and remove the former `plugins` chart values, image loaders, import paths and availability mounts. Do not reuse those values during the Helm upgrade. Keep the existing database and secret. Umbod neither converts nor deletes the historical records; they are not available through the new application.

[Port the required handlers](../extend/build-a-connector.md) to SDK declarations with mapping-based settings, an offline check and host-mediated HTTP. Deliver the source through administrator MCP or the shared core image. Treat each replacement as a new managed connector: review the source, enter credentials in the GUI, check settings, publish, activate capabilities and grant each one explicitly. Update callers to the new identities. Old settings, publication and permissions do not transfer.

### Upgrading from 0.2.0-beta.2

Review **Administration → Access → Permissions** before upgrading. Connector-wide grants no longer authorize managed SDK capabilities. Assign the required capabilities individually for each group and revoke obsolete connector-wide grants. No automatic conversion occurs. Downstream permissions are unchanged.

The standalone OpenAPI connector is no longer available. Before upgrading, record the operations and group grants you use. Recreate those operations as [SDK HTTP connectors](../extend/sdk-connector-http.md) and review their credentials and permissions before granting access. Umbod does not import the OpenAPI document or convert existing connectors.

### Upgrading from 0.0.1-beta.9

- **Administrator MCP:** it moved to a [private listener](#administrator-mcp). The tools are now `admin_discover`, `admin_inspect`, and `admin_apply`.
- **Files over MCP:** read file contents with `resources/read`, not `filesystem_read_file`. New folder shares are recursive unless you pass `recursive: false`.
- **Telemetry:** remove any public `/v1/*` route and point exporters at the [private collector](telemetry.md).
- **Files outside a namespace** are no longer visible. Their contents are not deleted. Export them before you upgrade.

## Map provider values to Umbod groups

Create and manage Umbod groups in **Administration → Access → Groups**. A Group ID is an Umbod identifier and cannot be changed after creation.

To delete a group, first check its grants, other uses and provider mappings. A mapped or in-use group cannot be deleted. Select the saved group, choose **Delete**, and check the exact ID, label and revision. Approval permanently removes the Umbod group and its tool exposure overrides, not the group at your identity provider. Cancel to leave it unchanged.

OAuth sign-ins get ordinary group permissions only from saved mappings. After deploying without mappings, sign in as an administrator and open **System settings → Group mappings**. For each group whose access should be restored, type the claim value in **Provider value** or choose a suggested value observed at login. Select the corresponding **Umbod group** separately, then choose **Save mapping** in the dialog. A value identical to a Group ID still needs a mapping. Existing groups and their permissions do not need to be recreated.

Umbod uses the configured OAuth issuer and `UMBOD_MCP_PERMISSION_CLAIM` for all mappings. Review saved mappings before changing either setting. Administrator membership is configured separately and does not depend on mappings. The Google MCP adapter does not currently expose the upstream issuer, so ordinary group mappings do not apply to those sign-ins.

Saved changes take effect on subsequent REST and MCP requests without a restart. Removing the last pair keeps an empty override. To delete the override, choose **Reset to built-in default**, check the pairs and approve. Both leave ordinary OAuth users without mapped access. The API and MCP workers must share the same application database, as they do in the standard Helm and Compose installations.

## Grant access to one user

With an upstream OIDC issuer configured, open **Administration → Access → Permissions → Users**. Search for someone who has signed in through that issuer. If a name is missing or ambiguous, check the user ID before saving. You can assign connector capabilities, published skills and shared namespace access, or change tool exposure. Exposure changes discovery, not access.

The editor shows direct assignments only. At sign-in, Umbod matches the verified issuer and subject, not a name or email address. Direct grants work without group mappings and apply alongside current group permissions. Removing a direct grant leaves any access through current groups intact. An MCP connection restricted to selected groups uses only those groups, never direct user grants.

Users keep their existing sign-in, personal connections and file ownership. These assignments create no managed credentials and require no agent opt-ins.

## MCP agent tokens

In **Administration → Access → Agents**, create a named agent. Names can repeat; each agent has its own identity and one current token. Choose zero or more groups and an expiry, or **Never**. Copy the secret when you issue or rotate the token. Store it in the agent's secret store and send it as a bearer credential on every HTTPS request to public `/mcp`. Do not put it in a URL.

Choose **Manage permissions** to assign shared connector capabilities, approved **Skills** or [filesystem access](../use/files.md#give-a-named-agent-access). Edits change direct assignments only. Removing a direct assignment leaves access through any group that still grants it. Removing all memberships leaves direct assignments intact. Changes apply on the next MCP request without rotating the token.

[Tool exposure overrides](../use/connectors.md#override-a-connector-for-one-agent) start off for both existing and new agents. No token rotation or migration is needed. While off, shared tools still follow granting groups and the deployment default. Changing exposure affects how a tool is called, not who may use it.

**Filesystem upgrades:** [review and re-enable access](#upgrade-filesystem-access) before relying on existing agent assignments. New agents start with both filesystem switches off.

Skills start off for new and existing agents. You can save direct assignments while Skills are off. Review inherited assignments, then select **Enable Skills** and **Save** to allow both direct grants and grants from current and future group memberships. Turning Skills off blocks both without deleting assignments. A skill does not grant access to the tools it describes.

If a group is deleted, the entire token stops working, even for direct grants. Recreating the group with the same ID doesn't restore access. Edit the agent to remove the stale membership or explicitly select its replacement before rotating the token or editing permissions. You can still revoke the token. See the [REST contract](../reference/rest-api.md#mcp-agent-administration).

For clients that use `mcp.json`, set `mcpServers.umbod.url` to your Umbod HTTPS endpoint ending in `/mcp`. Set `mcpServers.umbod.headers.Authorization` to `Bearer` followed by a space and the agent token. If the client supports environment variable expansion in headers, reference `UMBOD_AGENT_TOKEN` there and supply the token through the client's environment instead of saving it in the JSON file.

Agent tokens work with configured public OIDC authentication. REST and MCP workers must share the application database. Upgrade all workers together. Provider group mappings apply only to human OAuth. Agent tokens cannot authenticate to REST, telemetry or administrator MCP, or use personal connectors, Messaging, Events or connector tools set to **Ask**. Rotation, revocation and expiry invalidate the old bearer on the next MCP request, including in an existing session.

After upgrading to this version, reconnect existing OAuth MCP sessions and restart any pending MCP approvals. Existing OAuth group mappings do not need to change.

### Upgrade filesystem access

1. Drain old workers and deploy the API, MCP and frontend together. Do not mix versions. Review custom registrations before rollout: an ungated Filesystem registration already authorizes the full toolset without a master switch.
2. Open **Administration → Access → Permissions → Filesystem** for each agent. The v2 upgrade leaves assignments in place but resets both old opt-ins. Until you save **Enable Filesystem** again, agents cannot discover or call file tools. Reload stale editors after a conflict.
3. Review direct and group namespace assignments first. **Read and write** includes file deletion, not sharing. Enabling Filesystem gives the agent a private home and full rights on items it creates, even after losing parent access. Existing system-owned items stay system-owned.
4. Separately review **Allow file and folder shares**. This activates existing direct and group shares, including group **Delete** and **Share**. [Share permits granting any right](../use/files.md#share-a-file-or-folder). Leave it off unless needed. Save and [check access](../use/files.md#give-a-named-agent-access). Later disabling and re-enabling Filesystem preserves the saved item setting.

Unsupported legacy managed grants containing Delete or Share remain blocked in their entirety. Have an operator review and repair the affected records before reissuing valid grants. Saving unrelated shares does not convert them.

Rotation preserves the account, home and assignments but invalidates transfers and confirmations tied to the old token. Restart unfinished uploads with the new token. Revocation blocks the token without deleting the account. Permanent account removal retires the home and transfers ownership to the system. Files and other recipients’ shares survive; a new account with the same ID does not inherit ownership.

## Administrator MCP

Administrators can manage Umbod from an agent through three tools: `admin_discover`, `admin_inspect`, and `admin_apply`. With the [Local launcher](local.md), authorize your agent against the MCP URL printed at startup. In the default Helm deployment, these tools are served on a separate, private listener.

1. Forward the listener:

    ```bash
    kubectl -n umbod port-forward service/umbod-mcp-administrator 8013:8013
    ```

2. Add `http://localhost:8013/mcp` to your agent and sign in as an administrator.

**Check:** the agent lists `admin_discover`.

| To | Set |
| --- | --- |
| Turn the tools off | `config.features.mcp.administratorEnabled=false` |
| Serve administrator tools on the regular MCP endpoint | `core.mcp.administrator.hosting=shared` |
| Use another port or origin | `core.mcp.administrator.port` and `.baseUrl`, and register `<baseUrl>/auth/callback` with your OIDC provider |

[SDK connector authoring](../reference/built-in-tools.md#sdk-connector-authoring) is available on the administrator listener in `separate` mode and on the regular MCP endpoint in `shared` mode. It requires a verified administrator or an authorized Local administrator session, not a raw test bearer. It defaults on with implicit Local simulation and off otherwise. Change it under **Administration → System settings → SDK connectors**. The setting does not affect access to published SDK capabilities.

Administrators with connector setup access can [create personal OAuth connectors](../reference/built-in-tools.md#create-a-personal-oauth-connector), [edit policies](../reference/built-in-tools.md#edit-a-personal-oauth-policy) and [inspect and check setup](../reference/built-in-tools.md#check-personal-oauth-setup) without SDK authoring. Enable personal connections for creation and edits. Only creation can fetch provider metadata during preparation; inspection and receipt reads are local. Checks require a working [personal connector deployment](#personal-connectors). A missing OAuth callback can leave a connector saved but not ready. Both confidential client types require configured encryption.

Never add a public ingress for the private listener.

### Enable embedded connector review

Trust a host only if you control and have verified it. Trust covers connector, group, shared namespace, skill source and SDK binding deletion, mapping resets and personal OAuth creation and edits, not SDK authoring. Deletion prefers native confirmation. Personal OAuth setup never uses elicitation: it requires a verified MCP client and selects the trusted App first, then an authenticated browser if the App is unavailable. Deploy matching review bundles on the administrator MCP and API services. Without an eligible destination, preparation does not start. Once selected, the channel cannot change.

1. Configure OIDC on the MCP listener and sign in to the workspace as an administrator. Serve the workspace and its authenticated `/api` routes on the configured public site origin.
2. Give the host its own HTTPS OAuth Client ID Metadata Document (CIMD) URL. Use only exact HTTPS redirect URIs controlled exclusively by that host, with no wildcards, shared callbacks, open redirects or loopback redirects. Protect the host's OAuth tokens from the agent. Do not use the upstream OIDC client ID or a shared proxy registration.
3. Verify that the host isolates the App from the agent, renders the bundled resource at the workspace origin and supports authenticated same-origin REST requests. It must advertise `io.modelcontextprotocol/ui` with `text/html;profile=mcp-app` in `mimeTypes`, and `tech.umbod/admin-review` with `{"version":1,"isolatedWorkspaceOrigin":true,"authenticatedSameOriginRest":true}`. Do not loosen workspace framing or CORS protections.
4. Set `UMBOD_MCP_ADMINISTRATOR_TRUSTED_APP_CLIENT_IDS` on the process serving administrator tools to a JSON array of those metadata URLs. Restart the process and reconnect using the dedicated client. Umbod matches the downstream client ID in the signed MCP proxy access token, not a user claim or client name. Test tokens cannot enable this path.
5. Check that a personal OAuth setup request or a deletion request without native confirmation opens one review showing the intended connector. Cancel it and inspect the result. To withdraw trust, remove the URL and restart the process.

## GitHub App Skill Sources

Go to **Administration → Skill Sources → New skill source**. Choose **GitHub Public** for a public repository that needs no credentials, or **GitHub App** to use an app installation, including for private repositories.

### Set up and use a connection

1. In GitHub, [register a GitHub App](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/registering-a-github-app) with **Contents: Read-only** and **Metadata: Read-only** repository permissions. Leave webhooks inactive; no OAuth or user authorization is needed. Under **Only select repositories**, install the app on the one repository Umbod should import. Use a dedicated app to avoid giving its private key access to unrelated installations.
2. In the **GitHub App** setup step, select a saved connection or create one with these details:

    | Field | Where to get it |
    | --- | --- |
    | Name | The label administrators will see when choosing the connection. |
    | Repository URL | The HTTPS GitHub repository URL with host `github.com` and path `owner/repo`, without the `.git` suffix. |
    | Repository ID | The `id` field returned by GitHub's [Get a repository](https://docs.github.com/en/rest/repos/repos#get-a-repository) endpoint. Authenticate with access to the private repository. Use the numeric `id`, not `node_id`. |
    | App ID | **App ID** on the GitHub App's settings page. Use the numeric App ID, not the client ID. |
    | Installation ID | The number at the end of the app installation's settings URL. Open the installed app's configuration in the owning account or organization's settings. |
    | Private key | Generate and download an RSA private key from the GitHub App's settings. Paste the complete PEM, including the header, footer, and line breaks. |

    The private key is write-only: Umbod saves it in its existing secret store and never displays it after saving. No environment variable, Helm setting, injected secret, or deployment restart is needed.

3. Continue to the source details and enter the source name, Git ref, and directory. Check the configuration and review the preview before publishing.

### Rotate or revoke GitHub access

To rotate a key, generate a new key in GitHub, then open the connection step in the **GitHub App** setup and use **Rotate key** on the saved connection. Umbod verifies the replacement before saving it; Skill Sources keep the same connection. Remove the old key in GitHub after rotation. If the key is compromised, delete it immediately in GitHub.

To stop future imports, remove the repository from the GitHub App installation's selected repositories or uninstall the app. Revocation does not retract published copies or staged previews. Review and remove retained content in Umbod separately if it must no longer be accessible.

Back up the Umbod database and the existing OAuth storage directory together, and retain the Umbod root secret. Restore the directory to the same absolute path. Keep it on persistent storage shared by any API replicas that use the same database. If a crash or incomplete restore leaves a connection without its key, use **Rotate key** to enter a valid replacement.

## Deliver installed SDK connectors

The standard core image needs no packages. Administrator MCP authoring, built-ins and downstream MCP work independently of delivery. Omitting selection skips reconciliation without withdrawing previously delivered connectors. An empty string is invalid.

1. [Validate the unpacked distribution and build a derived core image](../extend/build-a-connector.md#build-a-wheel). Keep the recorded wheel metadata and sibling directories together outside Python import paths. Use the same immutable image on every API and MCP worker that shares the database.
2. In Helm, set `core.image.repository` and `core.image.tag` and supply `installedConnectors` as an object. The chart serializes it to `UMBOD_INSTALLED_CONNECTORS` for both workers and rolls the Pods when selection changes. Do not override selection through worker environment settings or secrets. Outside Helm, supply identical JSON to all hosted workers and restart them; Umbod does not watch files. [Local mode](local.md#run-the-app-locally) uses a file instead. Use at most 64 KiB with only `generation` and `packages`. Duplicate keys and unknown fields are invalid.
   - `generation` is an integer from 1 to 9223372036854775807, not a boolean. Increase it for every selection, path or content change, rollback and retry after failure. When upgrading the SDK validation profile, increase the generation for existing deliveries even if the files and selection are unchanged. The profile is part of the delivery snapshot.
   - `packages` is an array of up to 16 objects with exactly three fields. Use a unique canonical Python distribution `name` matching verified metadata, a unique absolute POSIX `dist_info` path to its unpacked `.dist-info` directory without traversal, and `directories`, an array of 1–16 exact declared directory names. No case-insensitive duplicates, globs or inferred additions.
3. Check startup diagnostics and **Administration → Connectors**. The first committed snapshot for a generation wins across the database. Older generations and identical retries do nothing; conflicting snapshots at the same generation do not overwrite it. Correct discrepancies and deploy a higher generation.

Invalid JSON or selection structure leaves persisted state unchanged. A storage error rolls back reconciliation; local files never substitute for saved revisions. Missing, mismatched or invalid selected data is a failed delivery, not a removal. Independent packages can succeed. Check startup diagnostics for first-delivery failures. A failed replacement clears the pending candidate but preserves prior availability and the active revision. It cannot restore a withdrawn connector.

The administrator overview counts each selected managed connector once, including prompt-only connectors. Tool totals count only active-revision tool declarations, with enabled totals restricted to those tools. Pending additions do not count. A failed delivery or pending icon change cannot replace the verified active icon.

A valid higher generation omitting a previously selected directory withdraws it and invalidates outstanding reviews. An empty `packages` array withdraws all installed connectors. Neither withdrawal nor removing files deletes history, configuration or grants. Successful reselection at a higher generation can restore access under the existing publication, readiness and permission rules. Review saved access before reselecting.

## Approve SDK reads

Prompts and resources run offline by default for both installed and MCP-authored connectors. Binding a target, publishing, granting a tool or testing a connection does not authorize network reads. Before approving a named GET, review the entire bundle, including helpers. Verify that every allowed path and parameter combination is side-effect-free and safe with the saved credentials. A GET can still change state or disclose data.

Set `UMBOD_CONNECTOR_READ_OPERATIONS` consistently on all workers and restart them together. Leave it unset or use an empty JSON array to allow no reads. Otherwise supply a JSON array of objects with exactly these string fields, without wildcards, duplicates within an object or extra fields:

- `source_sha256`: the 64 lowercase hexadecimal digits of the [validated source bundle digest](../extend/build-a-connector.md#validate-sdk-sources-offline), not the manifest digest, package hash or revision UUID.
- `operation_id`: the exact declared GET operation name.
- `target_id`: that operation’s declared target ID.
- `origin`: the saved canonical HTTPS origin, with a lowercase DNS hostname and no trailing slash, path, port, query or fragment.

The rule applies to **every** matching deployment of that source, not a particular connector UUID, handler or group. Review the access of each prompt and resource before enabling it. Raw requests, writes, redirects and undeclared operations are not allowed. The same restrictions apply inside helpers. A changed helper, asset or origin requires a matching approval. Remove obsolete entries when rolling out new policy, including after withdrawal, so reverting to earlier code cannot reuse them. Tool invocation follows its own target bindings.

## SDK connector HTTP credentials

In the SDK connector workspace, open **Configuration** and enter the API's HTTPS origin under **HTTP authentication**. Use a public DNS name without a port, path, query, or fragment. Save the origin even for a public API.

The connector declares what the API requires. As an administrator, choose how Umbod satisfies it:

| Requirement | Compatible choices |
| --- | --- |
| Unspecified | No authentication, manual Bearer token, or OAuth 2.0 client credentials |
| Bearer | Manual Bearer token or OAuth 2.0 client credentials |
| OAuth 2.0 | Client credentials with all required scopes |
| No authentication | No authentication |
| Token headers | Enter the complete set of values without prefixes. Umbod sends only the slots declared by each operation. |

For **OAuth 2.0 client credentials**, register a confidential application with the provider. It must support the client credentials grant with HTTP Basic client authentication (`client_secret_basic`) and issue Bearer tokens. This is a shared service identity, not an interactive user sign-in.

Verify the token endpoint independently of the API origin. The endpoint can use another public HTTPS host and must include its path, without a port, query, or fragment. Enter the client ID and secret, and approve only the scopes the integration needs. With no requested scopes, provider defaults may apply. Saving checks the configuration, not whether the provider will issue a token.

Umbod encrypts stored credentials with a key derived from the deployment root secret. A reviewed public-settings change can retain an untouched binding only while the reviewed version, target and approved scope still match. Changes to authentication require explicit human confirmation in the GUI, even without secrets. Switching providers or rotating credentials requires fresh values but no new connector revision or restart. Review the complete change before confirming. The previous credentials remain in place until the replacement succeeds. On a published connector, [removal](../use/connectors.md#remove-a-saved-http-destination) is a separate, irreversible action that blocks use until all targets are configured again. Revoke credentials at the provider if they may have been exposed.

At invocation time, Umbod requests a token from the approved endpoint and sends only the Bearer token to the API. Workers reuse tokens in memory until shortly before expiry. Tokens without a stated lifetime are not cached. A 401 response invalidates the rejected token for the next call. Umbod does not automatically replay a business request after an authentication failure.

Approve only origins you trust with the credential. The broker supplies it to the upstream, and the connector can read validated response data. An upstream can disclose the credential in a response even though Umbod never gives the connector the credential header.

## Services and ports

| Service | Port | Exposure |
| --- | ---: | --- |
| Workspace (`umbod-frontend`) | `3000` | Public at `/` |
| REST API (`umbod-api`) | `8000` | Public at `/api`. Keep the prefix |
| MCP (`umbod-mcp`) | `8011` | Public at `/mcp` |
| Administrator MCP (`umbod-mcp-administrator`) | `8013` | Private |
| Telemetry collector | `4318` | Private, off by default |
| Metrics | `8001`, `8012` | Private |

API and MCP run in one Pod and share one data volume. The workspace runs separately.

## Limits

| Limit | Default | Change with |
| --- | --- | --- |
| File upload size | 10 MiB | `config.filesystem.uploadMaxBytes`. Raise your gateway's body limit too |
| File preview and MCP read size | 1 MiB | `config.filesystem.previewMaxBytes` |
| Approval before an agent deletes a file | On | `UMBOD_REQUIRE_MCP_FILE_DELETION_APPROVAL` |

## Personal connectors

Umbod allows private hostnames such as Tailscale services for OAuth metadata discovery during administrator MCP preparation, the connector wizard’s endpoint check, personal sign-in and tool calls. Set `config.mcp.requirePublicIp: true` in Helm or `UMBOD_MCP_REQUIRE_PUBLIC_IP=true` for both the API and MCP processes to require public addresses. HTTPS and certificate checks still apply; loopback, link-local, and known cloud metadata addresses remain blocked. Use public-only mode if connector administrators or the OAuth servers they configure should not be trusted with private network access. Both services must be able to resolve and reach the connector, and users’ browsers must be able to reach its sign-in page.

[Personal connectors](../use/connectors.md#add-an-mcp-server) need a stable identity namespace. Set `UMBOD_PERSONAL_CONNECTIONS_IDENTITY_NAMESPACE` to the same value in `core.api.env` and `core.mcp.env`, and never change it: it decides who owns saved connections.
