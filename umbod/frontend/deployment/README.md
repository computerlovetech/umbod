# Static frontend deployment

**Module responsibility:** Non-root nginx runtime, SPA routing, public browser configuration, and optional local API forwarding. Bun builds the static adapter output; Node and application dependencies are absent from the runtime image.

## Entrypoints

- `start.sh` generates configuration atomically and starts nginx.
- `generate-config.sh` safely serializes `PUBLIC_API_BASE_URL` and `PUBLIC_MCP_BASE_URL` through jq as `apiBaseUrl` and `mcpBaseUrl` (defaults `/api` and `/mcp`). `PUBLIC_AUTH0_DOMAIN`, `PUBLIC_AUTH0_CLIENT_ID`, and `PUBLIC_LOGOUT_RETURN_URL` produce the public `logout` object; all absent produces null. Partial or invalid logout settings fail startup without exposing values. The domain is bare DNS, client ID is bounded without whitespace/control characters, and the return is the fixed HTTPS `/signed-out.html` destination. These are public identifiers, never credentials; production domain/client must match gateway configuration.
- `nginx.conf` uses writable temporary paths and port 3000.
- `default.conf.template` serves `/app-config.json`, independent `/system/health`, immutable assets, and the `200.html` SPA fallback. Missing `/_app/` assets return 404. HTML and public configuration use `Cache-Control: no-store`. Exact `/signed-out.html` serves the standalone dependency-free static page without SPA fallback, returning 404 if missing and always no-store. The gateway must expose that page publicly; sign-in is explicit and logout does not promise universal identity-provider session clearing or token revocation.

`API_PROXY_ORIGIN` is a server-only local routing setting, not browser configuration. Helm sets it to the Python API Service so local frontend port-forwards remain functional; nginx retains `/api/` and forwards Authorization, Cookie, Origin, and forwarded host/protocol headers. DNS resolution uses the container's resolver configuration in Docker and Kubernetes. Production ingress routes `/api` directly to Python without stripping the prefix. API requests must never fall through to the SPA shell or map to internal `/system` endpoints.

Only Python validates administrator credentials and permissions. The [Production gateway](../../docs/self-host/install.md#3-put-a-sign-in-gateway-in-front) must return `401` for unauthenticated API requests rather than login HTML. Local Compose uses the bundled workspace, not this nginx image. Configure the gateway login to request a JWT access token for `UMBOD_OIDC_AUDIENCE` and include the administrator membership claim. oauth2-proxy's `--set-authorization-header` forwards an ID token, which is not a substitute for an audience-selected API access token. External provider login and production session renewal require verification with the deployment's identity provider.
