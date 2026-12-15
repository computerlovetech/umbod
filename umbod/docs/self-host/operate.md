---
description: Day-two tasks for a self-hosted Umbod, such as scheduled cleanup, backup, upgrades, administrator MCP, ports, and limits.
---

# Operate

Day-two tasks for a self-hosted installation. Commands assume the `umbod` namespace and release name from [Install for a team](install.md).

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
| Application database (names, permissions, connector settings) | The persistent volume, mounted at `/app/data` |
| File contents | The same volume, or your [S3 bucket](s3.md) |

To upgrade:

1. Back up the database and the file contents.
2. Check `core.mcp.env.UMBOD_MCP_TOOL_EXPOSURE` in your Helm values or `UMBOD_MCP_TOOL_EXPOSURE` in your environment. Replace `flat` with `direct` and `gateway` with `deferred`. The old values prevent startup. If you use `codemode` or leave the setting unset, no change is needed. See [tool exposure modes](../reference/built-in-tools.md#connector-discovery-and-execution).
3. Rerun the `helm upgrade --install` command from [Install](install.md#4-install) with the new `--version`. Keep the same secret and use the updated values file.
4. Rerun the [checks](install.md#5-check).

Umbod does not migrate the database between incompatible versions. Rehearse an upgrade on a copy first.

### Upgrading from 0.2.0-beta.2

The standalone OpenAPI connector is no longer available. Before upgrading, record the operations and group grants you use. Recreate those operations as [portable HTTP connectors](../extend/portable-connector-http.md) and review their credentials and permissions before granting access. Umbod does not import the OpenAPI document or convert existing connectors.

Portable connectors now require manifest version 2. Validate each connector with the matching SDK before publishing it.

### Upgrading from 0.0.1-beta.9

- **Administrator MCP:** it moved to a [private listener](#administrator-mcp). The tools are now `admin_discover`, `admin_inspect`, and `admin_apply`.
- **Files over MCP:** read file contents with `resources/read`, not `filesystem_read_file`. New folder shares are recursive unless you pass `recursive: false`.
- **Telemetry:** remove any public `/v1/*` route and point exporters at the [private collector](telemetry.md).
- **Files outside a namespace** are no longer visible. Their contents are not deleted. Export them before you upgrade.

## Map provider values to Umbod groups

Create and manage Umbod groups in **Administration → Access → Groups**. A Group ID is an Umbod identifier and cannot be changed after creation.

OAuth sign-ins get ordinary group permissions only from saved mappings. After deploying without mappings, sign in as an administrator and open **System settings → Group mappings**. For each group whose access should be restored, type the claim value in **Provider value** or choose a suggested value observed at login. Select the corresponding **Umbod group** separately, then choose **Save mapping** in the dialog. A value identical to a Group ID still needs a mapping. Existing groups and their permissions do not need to be recreated.

Umbod uses the configured OAuth issuer and `UMBOD_MCP_PERMISSION_CLAIM` for all mappings. Review saved mappings before changing either setting. Administrator membership is configured separately and does not depend on mappings. The Google MCP adapter does not currently expose the upstream issuer, so ordinary group mappings do not apply to those sign-ins.

Saved changes take effect on subsequent REST and MCP requests without a restart. Removing all mappings revokes ordinary OAuth group access. The API and MCP workers must share the same application database, as they do in the standard Helm and Compose installations. Separate in-memory stores do not share saved mappings.

## MCP agent tokens

In **Administration → Access → Agent tokens**, administrators can issue, rotate, and revoke agent tokens. Choose 7, 30, 60, or 90 days, or choose **Never** for a token with no expiry. To issue a token through `POST /api/admin/tokens/agents`, specify an existing Umbod group and set `expires_at` to a future timestamp or explicitly to `null` for no expiry. The API returns the secret only on issuance or rotation. Store it in the agent's secret store and send it as a bearer credential on every HTTPS request to public `/mcp`. Do not put it in a URL.

For clients that use `mcp.json`, set `mcpServers.umbod.url` to your Umbod HTTPS endpoint ending in `/mcp`. Set `mcpServers.umbod.headers.Authorization` to `Bearer` followed by a space and the agent token. If the client supports environment variable expansion in headers, reference `UMBOD_AGENT_TOKEN` there and supply the token through the client's environment instead of saving it in the JSON file.

Agent tokens work with configured public OIDC authentication. REST and MCP workers must share the application database. Upgrade all workers before issuing a token with no expiry; older workers cannot read those credentials. The assigned Umbod group controls access to shared connector capabilities; provider group mappings only apply to human OAuth. Agent tokens cannot authenticate to REST, telemetry, or administrator MCP, and cannot use personal connectors, files, or tools that require human approval. Rotating or revoking a token invalidates the old bearer on the next MCP request, including in an existing session.

After upgrading to this version, reconnect existing OAuth MCP sessions and restart any pending MCP approvals. Existing OAuth group mappings do not need to change.

## Administrator MCP

Administrators can manage Umbod from an agent through three tools: `admin_discover`, `admin_inspect`, and `admin_apply`. In packaged [Local mode](local.md), authorize your agent against the MCP URL printed at startup. In the default Helm deployment, these tools are served on a separate, private listener.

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

[Portable connector authoring](../reference/built-in-tools.md#portable-connector-authoring) is available on the administrator listener in `separate` mode and on the regular MCP endpoint in `shared` mode. It requires a verified administrator. In configured deployments it is off by default; change it under **Administration → System settings → Portable connectors**. The setting does not affect access to published portable tools.

Never add a public ingress for the private listener.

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

## Portable connector HTTP credentials

In the Portable Connector workspace, open **Configuration** and enter the API's HTTPS origin under **HTTP authentication**. Use a public DNS name without a port, path, query, or fragment. Save the origin even for a public API.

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

Umbod encrypts stored credentials with the native connector configuration key. Switching providers or rotating credentials requires fresh values but no new connector revision or restart. The previous credentials remain in place until the replacement succeeds. Removing the binding blocks further use in Umbod; revoke credentials at the provider if they may have been exposed.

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

Umbod allows private hostnames such as Tailscale services for the connector wizard’s endpoint check and for Personal sign-in and tool calls. Set `config.mcp.requirePublicIp: true` in Helm or `UMBOD_MCP_REQUIRE_PUBLIC_IP=true` for both the API and MCP processes to require public addresses. HTTPS and certificate checks still apply; loopback, link-local, and known cloud metadata addresses remain blocked. Use public-only mode if connector administrators or the OAuth servers they configure should not be trusted with private network access. Both services must be able to resolve and reach the connector, and users’ browsers must be able to reach its sign-in page.

[Personal connectors](../use/connectors.md#add-an-mcp-server) need a stable identity namespace. Set `UMBOD_PERSONAL_CONNECTIONS_IDENTITY_NAMESPACE` to the same value in `core.api.env` and `core.mcp.env`, and never change it: it decides who owns saved connections.
