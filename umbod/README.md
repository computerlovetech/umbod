# Umbod development

For an overview and a quick start, see the [project README](../README.md).

## Run Local mode from this checkout

Use Docker Engine 28 or later (or equivalent Docker Desktop) and Compose v2 on a trusted workstation. From `umbod/` in a full checkout, build the app, SDK and workspace together. No settings, secret or prebuilt frontend are required.

Before starting, check `docker compose ls -a`, `docker ps` and host listeners (for example, `lsof -nP -iTCP:8000 -iTCP:8011 -sTCP:LISTEN` on macOS). Both ports must be free. If an existing workload owns either port or the target project, do not replace it. See [migration from split Compose](docs/self-host/standalone.md) before touching an old installation.

Use a clean checkout without legacy auto-loaded `.env` or override files. Preserve old configuration securely. Clear Compose overrides in your shell and avoid `-p` or `-f` so you use the intended project and file:

```bash
unset COMPOSE_PROJECT_NAME COMPOSE_FILE COMPOSE_PROFILES COMPOSE_ENV_FILES
docker compose up --build
```

The `umbod-local-dev` project runs one `umbod` service with the image's non-root Local launcher. Open [the workspace and API](http://127.0.0.1:8000) and [connect your local agent](docs/use/connect-agents.md#in-local-mode) to `http://127.0.0.1:8011/mcp`. Use `127.0.0.1`, not `localhost`. Authorize access to all groups for administrator tools on the same endpoint.

Local simulates an administrator. Keep both ports on loopback; other containers may still reach the listeners. Never forward or proxy them. Press Ctrl+C to stop and repeat the command to rebuild. The project-scoped `local-data` volume keeps SQLite, files and the generated root secret together at `/data`. Back it up as a unit. It is separate from the [nightly Docker and Python stores](docs/self-host/local.md). Compose does not forward operator settings.

## Integration and Production

From the repository root, run the deployed integration suite with Kind and Helm:

```bash
bash umbod/tests/kind-runtime/run.sh
```

Use [chart validation](#helm-chart-validation) for installation checks. For shared access, [install with Helm on Kubernetes](docs/self-host/install.md) with Production authentication, HTTPS and persistent secrets. Both Standalone and Cluster support Production. Cluster requires PostgreSQL and [S3](docs/self-host/s3.md).

## Develop individual services

For backend work use Python 3.14 and [uv](https://docs.astral.sh/uv/). Stop competing listeners. In `umbod/api/`, create a private `.env` **only for a new store**; otherwise reuse its existing secret. Leave `UMBOD_AUTH` unset for Local mode.

```bash
(umask 077; set -C; printf 'UMBOD_ROOT_SECRET=%s\n' "$(openssl rand -hex 32)" > .env)
uv sync
uv run umbod config validate
```

For a reload loop, start only the process you are working on from `umbod/api/`:

```bash
uv run umbod api serve --host 127.0.0.1 --port 8000 --reload
uv run umbod mcp serve --host 127.0.0.1 --reload
```

For frontend work, run `bun install --frozen-lockfile` then `bun run dev` in `umbod/frontend/`. Vite and editable Python installs do not bundle a workspace for the Local launcher. Use Local Compose for browser checks and the Kind suite for integration.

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
uv run --only-group docs mkdocs serve --dev-addr 127.0.0.1:8080
uv run --only-group docs mkdocs build --strict
```

The authoring server is available at `http://127.0.0.1:8080`.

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

For configured services only, configuration is driven by a small set of intent-based environment variables. The pydantic
`OperatorSettings` model is the only user-facing surface; it is mapped into an internal
`AppConfig` domain model that the API and MCP server consume.

- `UMBOD_PROFILE` selects `local` (default) or `production`. Omit `UMBOD_AUTH` entirely for Local simulation. Remove retired `UMBOD_AUTH=dev` entries; do not leave a blank value. Production requires `auth0`, `entra` or `google` with provider settings. Explicit Local OIDC or `none` does not simulate a user.
- `UMBOD_DEPLOYMENT_MODE` selects `standalone` or `cluster` independently of profile. Cluster requires PostgreSQL and S3-compatible file storage.
- `UMBOD_PUBLIC_SITE_ORIGIN`, `UMBOD_PUBLIC_API_ORIGIN`, `UMBOD_PUBLIC_MCP_ORIGIN` and `UMBOD_INTERNAL_API_ORIGIN` determine browser and service routing.
- Configured API and MCP processes require the same nonblank persistent `UMBOD_ROOT_SECRET`. Unlike the launcher, they do not generate it. [Operator settings](.env.example) are not inputs to Local Compose.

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

In Helm, set the same string in both `core.api.env` and `core.mcp.env` and roll out the change to every replica. Until the rollout
finishes, old replicas still enforce the previous policy.

## Client architecture

The administration frontend is a static SvelteKit SPA served by the Local launcher or by nginx on Kubernetes. Browser requests use the same-origin `/api` backend API; Production ingress routes it directly to Python. Public runtime addresses are delivered through `/app-config.json`.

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
