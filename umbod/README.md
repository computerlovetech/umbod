# Umbod development

For an overview and a quick start, see the [project README](../README.md).

## Run Local mode from this checkout

Clone the full repository. From its root, use Docker Engine 28 or later (or equivalent Docker Desktop) to build the workspace, SDK and app together. No `.env`, secret or prebuilt frontend is needed.

```bash
docker build -f umbod/api/Dockerfile -t umbod:checkout .
docker run --rm --name umbod-checkout --stop-timeout 30 \
  -p 127.0.0.1:8000:8000 -p 127.0.0.1:8011:8011 \
  -v umbod-checkout:/data umbod:checkout
```

The image runs `umbod local serve --container --data-dir /data` as an unprivileged user. Wait for both URLs, then open the printed workspace URL (use `127.0.0.1`, not `localhost`). Add the printed MCP URL as an HTTP server in a client on this computer and authorize it with access to all groups. The same endpoint serves regular and administrator tools; check for `admin_discover`.

Use a trusted workstation: other containers may reach the listeners. Keep publications on loopback and match each host port to its container port. Stop conflicting services first. Press Ctrl+C to stop; rebuild after changes and repeat the run command. The named volume keeps SQLite, files and the private root secret together. Back it up as a unit. The launcher ignores operator environment and dotenv settings. Don't attach existing Compose data to it.

## Configured service integration

Use these paths for integration work, not as prerequisites for Local mode. Run commands below from `umbod/` unless noted.

- **Split containers:** follow [Docker Compose setup](docs/self-host/standalone.md#install) with Compose v2 and a persistent operator secret. The workspace runs on `http://localhost:3010`, API health on `http://localhost:18010/system/health`, and MCP on `http://localhost:8011/mcp`. Administrator MCP uses `http://localhost:8013/mcp` unless you [select shared hosting](docs/self-host/standalone.md#sign-in).
- **Identity:** see [Local migration and non-admin testing](docs/self-host/local.md#local-administrator-identity) or [OIDC and shared access](docs/self-host/standalone.md#sign-in). Existing Production installations must review [host bindings and Traefik opt-ins](docs/self-host/standalone.md#production-routing-and-upgrades) before upgrading.
- **Storage:** use [bundled or external PostgreSQL](docs/self-host/standalone.md#use-postgresql) and [S3](docs/self-host/s3.md) when testing those integrations. Changing storage settings does not move data.
- **Kubernetes:** use the [Kind installation test](#helm-chart-validation) for this checkout, or [try a published chart](docs/self-host/local.md#try-it-on-kubernetes-instead).

### Reload individual services

For backend work use Python 3.14 and [uv](https://docs.astral.sh/uv/). Stop competing listeners. In `umbod/api/`, create a private `.env` **only for a new store**; otherwise reuse its existing secret. Leave `UMBOD_AUTH` unset for Local mode.

```bash
(umask 077; set -C; printf 'UMBOD_ROOT_SECRET=%s\n' "$(openssl rand -hex 32)" > .env)
uv sync
uv run umbod config validate
```

Run each command in its own terminal from `umbod/api/` so both read the same settings and relative data paths:

```bash
uv run umbod api serve --host 127.0.0.1 --port 18010 --reload
uv run umbod mcp serve --host 127.0.0.1 --reload
```

For frontend work, run `bun install --frozen-lockfile` then `bun run dev` in `umbod/frontend/`. Vite and editable Python installs do not bundle a workspace for the Local launcher. For end-to-end browser checks use the built workspace or Compose; a split frontend needs same-origin `/api` routing and matching [public origins](docs/self-host/standalone.md#serve-the-workspace-from-the-api).

### Checks

From the repository root:

```bash
uv run umbod/scripts/run_tests.py all
(cd umbod/api && uv run --locked ruff check .)
(cd umbod/frontend && bun run test && bun run lint && bun run check)
```

### Documentation

The static solution documentation is maintained in `docs/` and built with MkDocs Material. From `umbod`:

```bash
uv sync --only-group docs
uv run --only-group docs mkdocs serve
uv run --only-group docs mkdocs build --strict
```

The authoring server is available at `http://127.0.0.1:8000`.

### Helm chart validation

Run static chart validation from `umbod`:

```bash
deploy/helm/umbod/scripts/validate.sh
```

This requires Helm, kubeconform, and Python 3. Run the Docker-backed installation test with:

```bash
deploy/helm/umbod/scripts/kind-install-test.sh
```

The installation test requires Docker, Helm, Kind, and kubectl. It creates and removes a Kind cluster. Set `UMBOD_KIND_KEEP_CLUSTER=true` to retain a failed test cluster for investigation.

## Configuration

Configuration is driven by a small set of intent-based environment variables. The pydantic
`OperatorSettings` model is the only user-facing surface; it is mapped into an internal
`AppConfig` domain model that the API and MCP server consume.

- `UMBOD_PROFILE` selects `local` (default) or `production`. Omit `UMBOD_AUTH` entirely for Local simulation. Remove retired `UMBOD_AUTH=dev` entries; do not leave a blank value. Production requires `auth0`, `entra` or `google` with provider settings. Explicit Local OIDC or `none` does not simulate a user.
- `UMBOD_DEPLOYMENT_MODE` selects `standalone` or `cluster` independently of profile. Cluster requires PostgreSQL and S3-compatible file storage.
- `UMBOD_PUBLIC_SITE_ORIGIN`, `UMBOD_PUBLIC_API_ORIGIN`, `UMBOD_PUBLIC_MCP_ORIGIN` and `UMBOD_INTERNAL_API_ORIGIN` determine browser and service routing.
- Configured API and MCP processes require the same nonblank persistent `UMBOD_ROOT_SECRET`. Unlike the launcher, they do not generate it. `.env.example` is a Production checklist.

In Local mode with implicit simulation, personal connections are enabled automatically with the default namespace `test:umbod-local`. REST and authenticated Local MCP sessions use the same owner. Preserve the existing namespace and `UMBOD_ADMIN_SIMULATED_USER_ID` across restarts. Set `UMBOD_PERSONAL_CONNECTIONS_ENABLED=false` to opt out. Explicit enablement and real providers require an explicit namespace. Publication, grants, user enablement, OAuth consent and discovery are still required. See [personal connectors](docs/self-host/operate.md#personal-connectors).

Inspect configured services from `umbod/api/` with their environment (secrets redacted):

```bash
uv run umbod config validate
uv run umbod config show            # summary
uv run umbod config show --advanced # full resolved config
```

### User grant administration

Set `UMBOD_PERMISSIONS_USER_GRANTS_ENABLED=false` to remove Users from the permission editors
and block administrators from looking up users or reading, changing or removing their grants.
Groups and Agents remain available.

**Disabling administration does not revoke access.** Existing direct grants and tool exposure
overrides still apply. Remove unwanted assignments before disabling, or re-enable administration
to inspect and revoke them later. Sign-in, personal connections and filesystem sharing are unchanged.

By default, administrators can manage users with upstream authentication (Admin JWT or MCP OIDC)
and a configured issuer. The administrator's verified issuer must match exactly. Setting `true`
does not bypass these requirements. Simulated Local users have no Users picker, even with `true`.

Set the same value for API and MCP in the environment or Compose `.env`. For Helm, set it as
a string in both `core.api.env` and `core.mcp.env`. Recreate both Compose services with
`docker compose up -d api mcp` or roll out the change to every replica. Until the rollout
finishes, old replicas still enforce the previous policy.

## Client architecture

The administration frontend is a static SvelteKit SPA served by nginx, without a Node application server. Browser requests use the same-origin `/api` backend API; local static hosting proxies this prefix, while production Ingress routes it directly to Python. Public runtime addresses are delivered through `/app-config.json`.

Native clients can use the same API with bearer credentials. Production JWT verification requires the configured issuer, audience, and administrator membership. Browser login remains the responsibility of an external authentication gateway; API failures must not be replaced with login HTML. Cookie-bearing writes require a trusted Origin and `X-Umbod-Web-Request: 1`.

Connector setup executes in the backend with compensation on failure. UI validation and route guards never replace backend authorization. See [service routing and API access](docs/self-host/operate.md).

## Adding a permission recipient

For a new recipient using the existing four domains, start with the [registration contracts](api/src/umbod/core/group_grants/README.md). Keep persistence, membership resolution and lifecycle in the identity module. Resolve the exact target and its distinct current group instances in the supplied session. Revoke a credential without deleting assignments; on permanent removal, clear the exact kind and ID in the deletion transaction.

Register one immutable replacement policy in the [application collection](api/src/umbod/core/group_grants/registry.py). A non-login recipient needs neither a verifier nor a bearer. For public MCP, supply an in-session verifier and a uniquely sourced bearer binding. REST reserves those credentials rather than accepting them. Audit receives verified kind and ID, not secrets, claims or synthetic human ownership. Only the original agent binding retains legacy client attribution.

To make a filesystem recipient selectable in **Share**, supply `TargetRegistration.directory`. Use the supplied read session for bounded search and batched exact lookup. Return only `DirectoryEntry` values with the exact target and a safe display label. This directory is independent of sign-in and the administrator picker.

An authenticating recipient with Filesystem enabled uses the [same public MCP tools](docs/reference/built-in-tools.md#filesystem-tools) as a user. Its account is keyed by the filesystem issuer, recipient kind and target ID, separate from user subjects and token IDs. Keep this identity stable across rotations. Review [activation and upgrade rules](docs/self-host/operate.md#upgrade-filesystem-access) before registering an ungated kind: it gets its own home and retains ownership of items it creates.

For administrator selection, add the directory, labels, identity validation and URL handling to [picker composition](frontend/src/lib/components/admin/group-permissions/target-pickers.ts). The [admin catalogue](docs/reference/rest-api.md#permission-targets) supplies eligible categories and activation rules. Reuse the domain editors, routes, storage and runtime decisions without branching on the new kind.

The [backend](api/tests/umbod/core/permissions/test_permission_module_boundaries.py) and [editor](frontend/src/lib/components/admin/group-permissions/permission-boundaries.test.ts) checks guard these boundaries. Identity composition and historical migrations may name concrete identities. Exact group inheritance and group-instance updates remain group-specific; human-only policies still require a human caller. Different ownership or inheritance semantics need separate design.

## Endpoints

- Health: `GET /system/health`; frontend health measures static hosting only.
- Authenticated profile and UI capabilities: `GET /api/me/profile`, shared by administrators and ordinary users.
- Authenticated administration contract: `GET /api/admin/openapi.json`.
- Administration API: `/api/admin` only; legacy `/admin` API requests return 404.
- MCP card: `GET /.well-known/mcp/server-card.json` on `UMBOD_PUBLIC_MCP_ORIGIN`

## About the name

Umbod takes its name from Old Norse *umboð*: a mandate to act on another’s behalf. Its theme song is [MMMBop by Hanson](https://www.youtube.com/watch?v=NHozn0YXAeE).
