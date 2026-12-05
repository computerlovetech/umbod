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
2. Rerun the `helm upgrade --install` command from [Install](install.md#4-install) with the new `--version`. Keep the same secret and values file.
3. Rerun the [checks](install.md#5-check).

Umbod does not migrate the database between incompatible versions. Rehearse an upgrade on a copy first.

### Upgrading from 0.0.1-beta.9

- **Administrator MCP:** it moved to a [private listener](#administrator-mcp). The tools are now `admin_discover`, `admin_inspect`, and `admin_apply`.
- **Files over MCP:** read file contents with `resources/read`, not `filesystem_read_file`. New folder shares are recursive unless you pass `recursive: false`.
- **Telemetry:** remove any public `/v1/*` route and point exporters at the [private collector](telemetry.md).
- **Files outside a namespace** are no longer visible. Their contents are not deleted. Export them before you upgrade.

## Map provider values to Umbod groups

Create and manage Umbod groups in **Administration → Access → Groups**. A Group ID is an Umbod identifier and cannot be changed after creation.

OAuth sign-ins get ordinary group permissions only from saved mappings. After deploying without mappings, sign in as an administrator and open **System settings → Group mappings**. For each group whose access should be restored, type the claim value in **Provider value** or choose a suggested value observed at login. Select the corresponding **Umbod group** separately, then save the mapping. A value identical to a Group ID still needs a mapping. Existing groups and their permissions do not need to be recreated.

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
| Serve the three `admin_*` tools on the public MCP endpoint | `core.mcp.administrator.hosting=shared` |
| Use another port or origin | `core.mcp.administrator.port` and `.baseUrl`, and register `<baseUrl>/auth/callback` with your OIDC provider |

[Portable connector authoring](../reference/built-in-tools.md#portable-connector-authoring) requires the dedicated listener (`hosting=separate`) and must be enabled under **Administration → System settings → Portable connectors**. It is not available in shared hosting, even to administrators. The setting does not affect access to published portable tools.

Never add a public ingress for the private listener.

## Portable connector HTTP credentials

In the Portable Connector workspace, open **Configuration** and enter the HTTPS origin under **HTTP authentication**. Choose **No authentication** for a public API or **Bearer token** and enter the token. These settings are available automatically for each HTTP target declared by the connector. The origin must be a public HTTPS DNS name without a port, path, query, or fragment. Even when no token is needed, save the origin with **No authentication** before publishing.

Umbod encrypts the token at rest using the same key as native connector configuration and does not display it after saving. To rotate it, enter the replacement in the same form. No restart is required. Removing the HTTP configuration blocks subsequent use of the target; the configuration applies only to the current connector revision.

Approve only origins you trust with the credential. The broker supplies it to the upstream, and the connector can read validated response data. An upstream can disclose the credential in a response even though Umbod never gives the connector the Authorization header.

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

## Turn the filesystem off

Every instance has the [filesystem](../use/files.md) unless you turn it off. Turn it off when the instance should only serve connectors.

| Installation | Setting | Default |
| --- | --- | --- |
| Helm | `config.filesystem.enabled` | `true` |
| Docker Compose | `UMBOD_FILESYSTEM_ENABLED` in `.env` | `true` |
| Other deployments | `UMBOD_FILESYSTEM_ENABLED` on the API, MCP, and workspace containers | `true` |

With Helm, set the value and rerun the install command:

```yaml
config:
  filesystem:
    enabled: false
```

The value must be a YAML boolean. The chart rejects the string `"false"`, and it rejects `UMBOD_FILESYSTEM_ENABLED` in `core.api.env` and `core.mcp.env`. Umbod reads the setting at startup, so a change takes effect when the containers restart. There is no switch in the workspace.

With the filesystem off:

| Part | Behaviour |
| --- | --- |
| MCP | The [filesystem tools](../reference/built-in-tools.md#filesystem-tools), the sharing tools, and the file resources are not listed. Calling one fails as an unknown tool |
| Administrator MCP | The shared namespace operations are not offered. Other operations work as before |
| REST API | The [file endpoints](../reference/rest-api.md#files), including the upload transfer route, return `404` |
| Workspace | There is no **Files** page, no **Filesystem** tab under group permissions, and no filesystem section in **System settings** |
| Configuration | Umbod does not read or check the file content settings, such as the [S3 bucket](s3.md), and does not contact content storage. The chart does not require or check `config.filesystem.uploadMaxBytes` and `previewMaxBytes` |

Connectors, permissions, and all other tools are unchanged.

**Turning the filesystem off keeps your data.** File records stay in the database and file contents stay on the volume or in the S3 bucket. Nothing is deleted. Set the value back to `true` and restart, and the same files are available again. This holds when the database and file contents are on storage that survives a restart. A Helm install without `persistence.enabled=true` uses an ephemeral volume, and changing the value replaces the Pod, so its data is lost as on any other restart. Keep both in your [backups](#back-up-and-upgrade) while the filesystem is off.

**Check:** an agent's tool list contains no `filesystem_browse`, and `GET /api/me/filesystem/namespaces` returns `404`.

## Limits

The file limits apply only while the [filesystem is on](#turn-the-filesystem-off).

| Limit | Default | Change with |
| --- | --- | --- |
| File upload size | 10 MiB | `config.filesystem.uploadMaxBytes`. Raise your gateway's body limit too |
| File preview and MCP read size | 1 MiB | `config.filesystem.previewMaxBytes` |
| Approval before an agent deletes a file | On | `UMBOD_REQUIRE_MCP_FILE_DELETION_APPROVAL` |

## Personal connectors

Umbod allows private hostnames such as Tailscale services for the connector wizard’s endpoint check and for Personal sign-in and tool calls. Set `config.mcp.requirePublicIp: true` in Helm or `UMBOD_MCP_REQUIRE_PUBLIC_IP=true` for both the API and MCP processes to require public addresses. HTTPS and certificate checks still apply; loopback, link-local, and known cloud metadata addresses remain blocked. Use public-only mode if connector administrators or the OAuth servers they configure should not be trusted with private network access. Both services must be able to resolve and reach the connector, and users’ browsers must be able to reach its sign-in page.

[Personal connectors](../use/connectors.md#add-an-mcp-server) need a stable identity namespace. Set `UMBOD_PERSONAL_CONNECTIONS_IDENTITY_NAMESPACE` to the same value in `core.api.env` and `core.mcp.env`, and never change it: it decides who owns saved connections.
