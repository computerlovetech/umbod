# Umbod development

For an overview and a quick start, see the [project README](../README.md).

## Development setup

Clone the full monorepo rather than this directory alone. The API and container builds depend on packages elsewhere in the repository.

### Prerequisites

Everyday development uses:

- Git.
- Docker Engine with Docker Compose v2.
- Python 3.14 or newer.
- [uv](https://docs.astral.sh/uv/) for Python environments, dependencies, commands, tests, linting, and documentation.
- [Bun](https://bun.sh/) for frontend dependencies, scripts, tests, and checks. Do not use npm, pnpm, or Yarn in `frontend/`.
- curl for command-line health checks.

Kubernetes and Helm chart development additionally requires:

- Helm 3.
- kubeconform.
- Kind.
- kubectl.

The chart supports Kubernetes 1.25 or newer. CI currently uses Helm 3.17.3, kubeconform 0.6.7, Kind 0.27.0, and a Kubernetes 1.32 Kind node.

### Run the complete local stack

From `umbod`:

```bash
docker compose build
docker compose up -d
docker compose ps
curl --fail http://localhost:18010/system/health
```

Set a nonblank, persistent `UMBOD_ROOT_SECRET` in the environment or `.env` before starting. The default stack uses SQLite in the `umbod-data` Docker volume and simulated development authentication. See the [standalone guide](docs/self-host/standalone.md#use-postgresql) to use bundled or external PostgreSQL.

- Admin UI: `http://localhost:3010`
- API health: `http://localhost:18010/system/health`
- MCP server: `http://localhost:8011`

Administrator MCP defaults to the separate endpoint `http://localhost:8013/mcp`, published only on loopback by Compose. See [administrator MCP deployment](docs/self-host/operate.md#administrator-mcp) for private Helm access and explicit shared hosting.

Stop the default stack with `docker compose down`. Add `--volumes` only if you intend to delete its named data volume.

Production authentication can be exercised with `docker compose --profile auth up -d` after configuring the Auth0 values from `.env.example`.

### Run services from source

Install API dependencies from `umbod/api`:

```bash
uv sync
```

Run the API and MCP server in separate terminals:

```bash
uv run umbod api serve --reload
uv run umbod mcp serve --reload
```

Install and run the frontend from `umbod/frontend`:

```bash
bun install --frozen-lockfile
bun run dev
```

### Checks

Run the checks for the area being changed:

```bash
cd api
uv run pytest tests -k mcp
uv run pytest tests -k "not mcp"
uv run ruff check .

cd ../frontend
bun run test
bun run check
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

- `UMBOD_PROFILE`: `local` (default) or `production`.
- `UMBOD_AUTH`: `dev` (default when local), `auth0`, `entra`, or `google`.
- Topology origins (`UMBOD_PUBLIC_SITE_ORIGIN`, `UMBOD_PUBLIC_API_ORIGIN`,
  `UMBOD_PUBLIC_MCP_ORIGIN`, `UMBOD_INTERNAL_API_ORIGIN`) drive the derived
  API/MCP URLs, CORS origins, OIDC discovery/JWKS URLs, and the oauth2-proxy redirect.

All API and MCP server profiles require a nonblank `UMBOD_ROOT_SECRET`. Configure your own
persistent secret in the environment or `.env`, keep it stable across restarts, and use the
same value for API and MCP. No secret is generated. With that configured, `docker compose up`
starts the `local`/`dev` profile with a SQLite store and a simulated admin. Personal MCP server registration is enabled by default
for automatic selection in this `local`/`dev` profile, using the stable `test:umbod-local`
identity namespace when none is supplied. API and MCP derive the same authority across
restarts; preserve any existing explicit namespace because changing it changes ownership.
Personal REST requests automatically use the same configured Test User as Admin without a
separate Umbod sign-in; authenticated personal MCP contexts use that same owner. Preserve
`UMBOD_ADMIN_SIMULATED_USER_ID` as well as the namespace across restarts. This applies only
to local/dev simulation, never production, real providers or explicit user-verifier hooks.
An empty eligible catalogue is valid: publication, explicit connector/tool grants, user
enablement, downstream OAuth consent and discovery remain required.
Set `UMBOD_PERSONAL_CONNECTIONS_ENABLED=false` to opt out. Explicit `true` still requires
an explicit namespace. Real providers and production require an explicit namespace and
never inherit this development fallback. Owner OAuth still requires durable persistence (file-backed SQLite or PostgreSQL),
a stable configured root secret and supported provider policy; no secret is generated,
and development authentication does not provide real-account sign-in. See the
[identity policy](docs/self-host/operate.md#personal-connectors).
`.env.example` remains the production checklist.

Inspect the resolved configuration (secrets redacted):

```bash
uv run umbod config validate
uv run umbod config show            # summary
uv run umbod config show --advanced # full resolved config
```

## Client architecture

The administration frontend is a static SvelteKit SPA served by nginx, without a Node application server. Browser requests use the same-origin `/api` backend API; local static hosting proxies this prefix, while production Ingress routes it directly to Python. Public runtime addresses are delivered through `/app-config.json`.

Native clients can use the same API with bearer credentials. Production JWT verification requires the configured issuer, audience, and administrator membership. Browser login remains the responsibility of an external authentication gateway; API failures must not be replaced with login HTML. Cookie-bearing writes require a trusted Origin and `X-Umbod-Web-Request: 1`.

Connector setup executes in the backend with compensation on failure. UI validation and route guards never replace backend authorization. See [service routing and API access](docs/self-host/operate.md).

## Endpoints

- Health: `GET /system/health`; frontend health measures static hosting only.
- Authenticated profile and UI capabilities: `GET /api/me/profile`, shared by administrators and ordinary users.
- Authenticated administration contract: `GET /api/admin/openapi.json`.
- Administration API: `/api/admin` only; legacy `/admin` API requests return 404.
- MCP card: `GET /.well-known/mcp/server-card.json` on `UMBOD_PUBLIC_MCP_ORIGIN`

## About the name

Umbod takes its name from Old Norse *umboð*: a mandate to act on another’s behalf. Its theme song is [MMMBop by Hanson](https://www.youtube.com/watch?v=NHozn0YXAeE).
