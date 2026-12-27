# Umbod

Try the Umbod workspace, REST API, and MCP server locally. Install `umbod` in a fresh Python 3.14 virtual environment, then run `umbod local serve`. Open the workspace URL printed at startup. The app runs in **Local mode** on loopback without a team sign-in. To connect an agent, use the printed MCP URL and authorize the connection in your client. See the [local installation guide](https://umbod.ai/docs/self-host/local/) for beta installs and migration from the old SDK.

## Hosting boundary

[`umbod.hosting`](src/umbod/hosting/README.md) is the supported Python application-composition API. `umbod api serve` hosts public REST and an optional private collector in one process and event loop; MCP remains a separate service. Its contract documents supported injections, resource ownership, compatibility checks, and remaining HTTP and persistence coupling.

## SDK connector delivery

Set `UMBOD_INSTALLED_CONNECTORS` identically on hosted API and MCP workers to select [installed connector data](https://umbod.ai/docs/self-host/operate/#deliver-installed-sdk-connectors) in the shared core image. Omitting the variable skips reconciliation and does not withdraw earlier deliveries. Only verified stored revisions run in Monty. Publication, activation, revision review and individual grants are separate administrator actions.

## Telemetry ingestion

The private collector listener accepts authenticated OTLP/HTTP JSON and protobuf logs, metrics, and traces under `/v1` (default port 4318). Public REST never exposes ingestion routes. The API host shares one analytics runtime between collector writes and administrator queries. `--reload` adds a development watcher; its serving child still owns both listeners in one PID. `umbod telemetry serve` remains available for independent external deployments, whose analytics history is not automatically dashboard-visible. Accepted exports use the shared structured stdout logger with checked write acknowledgements; ingestion is disabled by default. See the [receiver module](src/umbod/rest/telemetry/README.md) for module responsibilities.

## Development

`.python-version` selects Python 3.14 for local and CI commands, matching the deployed image. The current locked dependency set is not yet compatible with Python 3.15.

```bash
uv sync
uv run umbod api serve --reload
uv run umbod mcp serve --reload
```

## Tests

See [backend tests](tests/README.md) for the full-suite command and shared persistence fixture ownership.

# Python distribution

The app distribution is `umbod`. It includes the built workspace and depends on `umbod-sdk`, which provides the `umbod_sdk` imports and the separate `umbod-sdk` command. Connector source is delivered separately as data.

The release workflow builds the workspace before building the app wheel. A direct backend-only wheel build does not bundle the workspace.

For separate REST and MCP deployments that only need the standalone interfaces, run `bun run build:standalone` in `umbod/frontend`, then `UMBOD_STANDALONE_BUILD_DIR=../frontend/build uv build --wheel` in `umbod/api`. This packages the connector setup and file upload MCP Apps and browser deletion review HTML. Managed file uploads are unavailable without the upload bundle. It does not provide the workspace required by `umbod local serve`. Use `UMBOD_FRONTEND_BUILD_DIR` instead for a full workspace build.
