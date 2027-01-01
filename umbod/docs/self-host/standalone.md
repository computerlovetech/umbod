---
description: Run the full Umbod stack with Docker Compose — no Kubernetes — on a server or your computer.
---

# Run standalone with Docker Compose

For everyday use on your computer, [run Local mode in one container](local.md#run-one-docker-container). Use Compose to test or operate separate workspace, API and MCP services with an operator-managed secret. The default stack uses SQLite and a simulated Local administrator. Keep it private.

The stack is the same early-beta, single-instance deployment as the Helm chart: it is not highly available. For shared access with real sign-in, see [Install for a team](install.md) for the identity requirements that apply to any deployment.

The `umbod` image now defaults to [single-user Local mode](local.md#run-one-docker-container). Compose and Helm already select their server commands explicitly. If you run a configured API container directly and previously relied on the image default, append `umbod api serve` after the image name. For a configured MCP container, use `umbod mcp serve`.

## Before you start

You need Docker Engine with Compose v2, Git, and OpenSSL.

On Windows, disable Git's line-ending conversion when cloning. Without it, `core.autocrlf` rewrites the frontend startup script with CRLF endings and the frontend container crash-loops with `set: line 2: illegal option -`:

```bash
git clone --config core.autocrlf=false https://github.com/computerlovetech/umbod
```

## Install

1. For a new store, create a persistent root secret next to the Compose file. From the directory containing the clone, run the following commands. For an existing installation, keep the same secret and review [Local migration](local.md#migrate-configured-services) or [Production routing changes](#production-routing-and-upgrades) instead:

    ```bash
    cd umbod/umbod
    (umask 077; set -C; printf 'UMBOD_ROOT_SECRET=%s\n' "$(openssl rand -hex 32)" > .env)
    ```

2. Build and start the default SQLite stack. For a custom image follow [Select installed connectors](#select-installed-connectors) instead. For another database, see [Use PostgreSQL](#use-postgresql):

    ```bash
    docker compose build
    docker compose up -d
    ```

3. Check that all services are healthy:

    | Endpoint | Purpose | URL |
    | --- | --- | --- |
    | Workspace | Admin UI | http://localhost:3010 |
    | API | REST API | http://localhost:18010/system/health |
    | MCP server | Streamable HTTP MCP | http://localhost:8011/system/health |
    | Administrator MCP | Admin-only MCP tools | http://localhost:8013/system/health |

**Check:** every URL above returns `200`, and [http://localhost:3010](http://localhost:3010) opens the workspace.

## Serve the workspace from the API

If you run the configured server directly, you can serve the workspace at `/` and REST at `/api` on the same listener. Use a package with the full frontend build (`200.html` and `_app/`), not a standalone-pages-only build. When building a wheel, set `UMBOD_FRONTEND_BUILD_DIR` to the full Svelte build directory. Choose either command:

```bash
umbod api serve --with-frontend
UMBOD_API_WITH_FRONTEND=true umbod api serve
```

By default the API serves no workspace and needs no frontend assets. The flag enables hosting even if the setting is false. Otherwise the process environment takes precedence over `.env`. Restart to change the selection, even with `--reload`. The separate nginx frontend remains supported; Compose and Helm defaults are unchanged.

Run `umbod mcp serve` separately. Route the workspace and `/api` to the API listener without stripping the API prefix. Set these variables on **both the API and MCP processes**:

```dotenv
UMBOD_PUBLIC_SITE_ORIGIN=https://app.example.org
UMBOD_PUBLIC_API_ORIGIN=https://app.example.org
UMBOD_PUBLIC_MCP_ORIGIN=https://mcp.example.org
```

Use the same browser-visible origin for the workspace and API: scheme, hostname and non-default port, without a path or `/api`. Do not use the internal bind address. If the defaults don't match your public origin, CSRF checks can reject cookie-authenticated changes, connector setup can fail, and OAuth callbacks and generated links can point to the wrong host.

`UMBOD_PUBLIC_MCP_ORIGIN` is the MCP server's own public HTTP(S) origin, without `/mcp` or any other path. The browser reads that origin and the `UMBOD_FILESYSTEM_PREVIEW_MAX_BYTES` limit from `/app-config.json`.

Hosting does not change authentication, storage or root-secret requirements. Anyone who can reach the listener can read the static files and browser configuration. For shared access, set `UMBOD_PROFILE=production`, configure `UMBOD_AUTH` and the corresponding OIDC settings, restrict direct access and put a TLS sign-in gateway in front. The flag alone does not switch off Local simulation. Strip untrusted identity headers and forward the user's access JWT to the API in `X-Auth-Request-Access-Token` or the configured header. See [Install for a team](install.md).

For Auth0 logout, set all three public values or leave all three unset: `PUBLIC_AUTH0_DOMAIN` (bare DNS name), `PUBLIC_AUTH0_CLIENT_ID` and `PUBLIC_LOGOUT_RETURN_URL` (exactly `https://<dns-name>[:port]/signed-out.html`, without a query or fragment). Never use a client secret. Allow that return URL in Auth0 and let the gateway serve `/signed-out.html` without sign-in so logout does not immediately trigger another login.

## Select installed connectors

For [operator delivery](operate.md#deliver-installed-sdk-connectors), build the frontend separately with `docker compose build frontend`. Pull or build the trusted derived core image outside Compose, set `UMBOD_CORE_IMAGE` to its immutable tag and set `UMBOD_INSTALLED_CONNECTORS` to the selection JSON in the same environment. Start with `docker compose up -d --no-build`. API and MCP share that image and selection. Do not run a full Compose build or use `--build` with that tag: the repository build creates the plain core image. Follow the same rule for upgrades and PostgreSQL deployments.

Leave selection unset to skip delivery. To withdraw all installed connectors, deploy a higher generation with an empty package list.

## Use PostgreSQL

Choose bundled PostgreSQL 19 or an external server. API and MCP must use the same database and schema with SQL messaging so MCP picks up committed changes. Switching backends does not migrate any data; back up existing storage before switching.

### Bundled PostgreSQL

Set a nonblank `UMBOD_POSTGRESQL_PASSWORD` in the same `.env` file as the root secret. Generate a strong password with `openssl rand -hex 32` and restrict access to the file. There is no default password. The overlay supplies the password separately from the fixed connection URI, so URI percent-encoding is not needed. If a password contains Compose-sensitive characters such as `$`, use a single-quoted value in `.env`.

From the `umbod` directory that contains the Compose files, build and start the stack with `docker compose -f docker-compose.yml -f docker-compose.postgresql.yml up -d --build`.

The database is on a private Compose network with no published port. API waits for PostgreSQL, and MCP waits for a healthy API. The overlay selects the `public` schema in the `umbod` database for both services and keeps messaging on SQL.

Use both Compose files for subsequent operations. To recreate API and MCP without removing database data, run `docker compose -f docker-compose.yml -f docker-compose.postgresql.yml up -d --force-recreate api mcp`. To stop and remove the containers while preserving data, run `docker compose -f docker-compose.yml -f docker-compose.postgresql.yml down`. The database image uses the password to initialize a new volume only; changing `.env` does not rotate the role password in an existing database. When rotating, update the role password in PostgreSQL and recreate API and MCP with the matching value.

### Upgrading bundled PostgreSQL from 16

This applies only if you ran the PostgreSQL 16 Compose overlay from `main` before beta.3. Beta.2 did not ship that overlay.

Stop API and MCP to prevent writes, then use the PostgreSQL 16 overlay to take a logical backup. In a separate Compose override file, set `volumes.umbod-postgresql-data.name` to a new, unused volume name. Keep the same Compose project name so `umbod-data` stays attached, and pass the new override last on this and future Compose commands. Start only the `postgresql` service, restore the backup, and verify the restored data before starting API and MCP. Keep the old volume until the upgrade is verified. The PostgreSQL 19 overlay mounts its volume at `/var/lib/postgresql`; changing the mount or image alone does not upgrade the data.

### External PostgreSQL

Provision a PostgreSQL database and schema dedicated to Umbod. Umbod tests against PostgreSQL 19 in CI. Provide a login role with `USAGE` and `CREATE` on that schema and ownership of existing Umbod objects; Umbod does not need a superuser. Both application containers must be able to reach the server. Configure TLS according to the database provider's requirements.

The default `UMBOD_DEPLOYMENT_MODE=standalone` accepts SQLite or PostgreSQL. Set `UMBOD_DEPLOYMENT_MODE=cluster` to require PostgreSQL and S3-compatible file storage for API and MCP. Set `UMBOD_FILESYSTEM_CONTENT_BACKEND=s3`, `UMBOD_FILESYSTEM_S3_BUCKET` and `UMBOD_FILESYSTEM_S3_REGION` and [configure bucket access](s3.md#set-up). The mode is independent of authentication and does not move data or add replicas.

Set `UMBOD_CONNECTOR_STORE=postgresql`, `UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN` (a Psycopg connection URI or keyword/value connection string), and `UMBOD_MCP_MESSAGING_TRANSPORT=sql` in `.env`. Optionally set `UMBOD_CONNECTOR_STORE_POSTGRESQL_SCHEMA` to the provisioned schema if it is not `public`. If including credentials in a URI, percent-encode reserved characters in the username and password. Keep the DSN secret. Compose passes the same settings to API and MCP; it does not start an external database or wait for it to be ready.

Make the external database available first, then run `docker compose up -d --build` with the base file only. With PostgreSQL selected, invalid settings or an unusable database prevent startup; Umbod does not fall back to SQLite. Do not share rendered Compose configuration, which can include database credentials.

## Where the data lives

The `umbod_umbod-data` named volume contains the SQLite application database (`umbod.sqlite3`) when used. It also holds other files such as `analytics.sqlite3` and local uploaded files; those are not moved to PostgreSQL. Bundled PostgreSQL keeps its database files in the separate `umbod_umbod-postgresql-data` named volume. These are the default volume names; Compose prefixes them with the project name. Both volumes survive `docker compose down` and container replacement.

The application containers are distroless and have no shell. To inspect or back up the volume, use a helper container:

```bash
docker run --rm -v umbod_umbod-data:/data alpine ls -la /data
```

!!! warning "Back up before applying database revisions"
    SQLite and PostgreSQL apply supported forward migrations at startup. Inspect [application database migrations](operate.md#application-database-migrations) before upgrading. An incompatible database may require restoring a backup.

## Sign-in

Leave `UMBOD_AUTH` unset for the default Local profile. Keep the loopback publications private and use only trusted containers. For a non-admin test, see [Local administrator identity](local.md#local-administrator-identity).

Connect a local MCP client to `http://localhost:8011/mcp` and authorize the connection. For administrator tools, separately authorize `http://localhost:8013/mcp`. A configured test bearer can exercise ordinary authorized integration operations but does not establish trusted Local filesystem identity or SDK draft authorship.

For shared administrator hosting, use Compose 2.24.4 or newer and run:

```bash
docker compose -f docker-compose.yml -f docker-compose.mcp-shared.yml up -d
```

This removes the separate administrator port. Reconnect on port 8011 with access to all groups. Use both files for subsequent Compose operations.

### Production routing and upgrades

Set `UMBOD_PROFILE=production` and `UMBOD_AUTH` to `auth0`, `entra` or `google`. Configure the provider, public origins, access rules, TLS and sign-in gateway before exposing the services. Use `.env.example` as a checklist and [Install for a team](install.md) for identity requirements. The Compose `auth` profile starts an optional gateway; it does not select Production or supply provider credentials. Production never falls back to simulation or accepts the Local test bearer.

**Before upgrading an existing Production stack**, check how traffic reaches it. Compose now publishes on loopback and disables Traefik routing by default, even with Production authentication. Set only the options your deployment needs:

- If you rely on the bundled routing labels, verify their host rules, TLS and gateway configuration, then set `UMBOD_TRAEFIK_ENABLED=true`. Traefik on the container network does not need wider host bindings.
- If an external gateway needs host ports, set `UMBOD_PUBLISH_ADDRESS` to the required private interface address and firewall it to the gateway. This changes the API, public MCP, frontend and optional proxy publications together. Keep the separate administrator listener private.

Never enable external routing for simulated services. Recreate the affected services with your usual Compose files and profiles. Check `docker compose ps`, then verify sign-in and MCP authorization through the public origins and confirm that direct access cannot bypass the gateway.

## Operate

Stop the SQLite or external PostgreSQL stack:

```bash
docker compose down
```

Adding `--volumes` deletes the named volumes declared in the selected Compose files. This deletes `umbod-data` and, with the bundled overlay, the PostgreSQL data volume as well. It does not delete data on an externally managed database.

Back up the data volume and any PostgreSQL database before upgrading. For SQLite or external PostgreSQL, pull the source and rebuild:

```bash
git pull
docker compose build
docker compose up -d
```

For bundled PostgreSQL 16, follow the [major-version upgrade steps](#upgrading-bundled-postgresql-from-16) before starting the updated stack. If you already use bundled PostgreSQL 19, pull the source and repeat the [bundled startup command](#bundled-postgresql), including any volume override you use.

## Next

1. [Add a connector](../use/connectors.md) and grant a group access. For downstream MCP servers, note that endpoints must be reachable from the Umbod containers and use HTTPS (plain HTTP is accepted for loopback URLs only).
2. Add `http://localhost:8011/mcp` to your agent as a remote HTTP MCP server. See [Connect an agent](../use/connect-agents.md).

Agents on other machines cannot reach your `localhost`. For that, [install for a team](install.md).
