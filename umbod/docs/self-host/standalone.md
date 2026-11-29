---
description: Run the full Umbod stack with Docker Compose — no Kubernetes — on a server or your computer.
---

# Run standalone with Docker Compose

Run Umbod on a single host with Docker Compose. This path installs the workspace, API, and MCP server as containers with SQLite persistence and development sign-in. It needs no Kubernetes, Helm, or kind, and suits a small server or a long-running evaluation setup.

The stack is the same early-beta, single-instance deployment as the Helm chart: it is not highly available. For shared access with real sign-in, see [Install for a team](install.md) for the identity requirements that apply to any deployment.

## Before you start

You need Docker Engine with Compose v2, Git, and OpenSSL.

On Windows, disable Git's line-ending conversion when cloning. Without it, `core.autocrlf` rewrites the frontend startup script with CRLF endings and the frontend container crash-loops with `set: line 2: illegal option -`:

```bash
git clone --config core.autocrlf=false https://github.com/computerlovetech/umbod
```

## Install

1. Create a persistent root secret in an environment file next to the compose file. Umbod derives its encryption keys from it; never change it later:

    ```bash
    cd umbod/umbod
    printf 'UMBOD_ROOT_SECRET=%s\n' "$(openssl rand -hex 32)" > .env
    ```

2. Build and start the stack:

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

## Where the data lives

Compose stores SQLite data in the `umbod_umbod-data` named volume. It contains `umbod.sqlite3`, `analytics.sqlite3`, and the uploaded-file directory. It survives `docker compose down` and container replacement.

The application containers are distroless and have no shell. To inspect or back up the volume, use a helper container:

```bash
docker run --rm -v umbod_umbod-data:/data alpine ls -la /data
```

!!! warning "No SQLite schema migrations between versions"
    Umbod does not migrate SQLite schema or persisted data between releases. Back up the volume before upgrading, and reset persistent storage when deploying an incompatible version.

## Sign-in

With the default `local` profile and development authentication, sign-in is simulated.

- The workspace and REST API accept a token sent in the `X-Auth-Request-Access-Token` header as a simulated administrator.
- MCP clients authenticate with the development bearer token: an unsigned JWT whose claims carry the test user and its groups. You can replace it by setting `UMBOD_MCP_TEST_BEARER_TOKEN` in `.env`; the value must be a JWT.

Development sign-in trusts any caller who can reach the ports. Keep them bound to loopback or a trusted network, and do not expose this setup to the internet. For shared access, put a sign-in gateway and TLS in front as described in [Install for a team](install.md).

## Operate

Stop the stack:

```bash
docker compose down
```

Add `--volumes` to also delete the SQLite data and uploaded files.

Upgrade to a newer Umbod revision by pulling the source and rebuilding. Because SQLite storage is not migrated between versions, back up the volume first:

```bash
git pull
docker compose build
docker compose up -d
```

## Next

1. [Add a connector](../use/connectors.md) and grant a group access. For downstream MCP servers, note that endpoints must be reachable from the Umbod containers and use HTTPS (plain HTTP is accepted for loopback URLs only).
2. Add `http://localhost:8011/mcp` to your agent as a remote HTTP MCP server. See [Connect an agent](../use/connect-agents.md).

Agents on other machines cannot reach your `localhost`. For that, [install for a team](install.md).
