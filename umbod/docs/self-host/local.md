---
description: Run a single-user Umbod workspace on your computer with Docker, pip, or uv.
---

# Try it locally

Choose **one** way to start: [Docker](#run-one-docker-container), [pip](#install-with-pip), or [uv](#install-with-uv). You don't need a team account or Kubernetes.

Local mode trusts processes on your computer. Use a trusted workstation and never expose or forward the workspace or MCP port. For shared access, [install for a team with Helm](install.md).

## Run one Docker container

Use Docker Engine 28 or later, or Docker Desktop with an equivalent engine. Both host ports (8000 and 8011) must be free. This command pulls the nightly image from GitHub Container Registry and starts the single-user workspace, API, and MCP endpoint in Local mode. No source checkout, Compose, or separate database is needed.

```bash
docker run --rm --pull always --name umbod-local --stop-timeout 30 \
  -p 127.0.0.1:8000:8000 \
  -p 127.0.0.1:8011:8011 \
  -v umbod-local:/data \
  ghcr.io/computerlovetech/umbod:nightly
```

Open [the workspace](http://127.0.0.1:8000) and [connect your local agent](../use/connect-agents.md#in-local-mode) to `http://127.0.0.1:8011/mcp`. Use `127.0.0.1` rather than `localhost`.

!!! warning "Local access only"
    Local mode does not require team sign-in. Umbod listens on `0.0.0.0` inside the container; publishing ports on `127.0.0.1` limits host access but does not isolate Umbod from other containers. Run this only on a workstation where you trust local processes and container workloads. Do not use host networking, port forwarding, or a reverse proxy. Use [the team deployment](install.md) for shared access.

Umbod runs in the foreground and shows its logs in your terminal. Press Ctrl+C to stop and remove the container. The `umbod-local` volume keeps your database, files, and generated root secret. Back up the volume before rerunning with a newer nightly image.

## Run the app locally

Use pip or uv with the exact app version below. An unpinned install can give you a placeholder. Older `umbod` releases contain the SDK, not the app. Start in a fresh environment rather than upgrading an SDK installation in place. If the pinned version is unavailable from your package index, [use Docker](#run-one-docker-container).

### Install with pip

You'll need Python 3.14 with venv and pip. In Bash or Zsh, start in a directory without an existing `.venv`:

```bash
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install 'umbod=={{ release.sdkVersion }}'
umbod local serve
```

To restart in a new terminal, return to that directory, activate the environment and run `umbod local serve` again. [Open the workspace](#open-the-workspace).

### Install with uv

Install [uv](https://docs.astral.sh/uv/getting-started/installation/). It can download Python 3.14 and installs the command in its own environment:

```bash
uv tool install --python 3.14 'umbod=={{ release.sdkVersion }}'
umbod local serve
```

If your shell can't find `umbod` after installation, run `uv tool update-shell`, reopen your terminal and run `umbod local serve` again.

### Open the workspace

Open the workspace URL printed at startup. The **Local mode** workspace is for one user on this computer and does not require a team sign-in. The pip and uv installations share the same local data by default, separate from the Docker volume. The workspace and MCP endpoint listen on `127.0.0.1`. Do not expose either listener to the network or forward its port. Stop the app with Ctrl+C; local data is kept in `~/.umbod/local` unless you pass `--data-dir`.

Umbod tries port `8000` for the workspace and API and `8011` for MCP. If either default is already in use, Umbod picks a free port for that listener and prints the actual URLs once both are ready. Use `--ui-port` or `--mcp-port` to require a specific port; Umbod reports an error if that port is unavailable.

To deliver [installed connectors](operate.md#deliver-installed-sdk-connectors), pass `--installed-connectors PATH` once to `umbod local serve`. The UTF-8 JSON file selects validated unpacked distributions on this computer, outside Python import paths. Local mode does not load selection from the environment. Omitting the option leaves prior delivery state alone. Keep the existing data directory and root secret when upgrading.

Local mode shows warnings and errors by default. Use `--log-level info` for routine logs or `--log-level error` for errors only. The startup screen and ready URLs stay visible at every level.

To [connect an agent locally](../use/connect-agents.md#in-local-mode), use the MCP endpoint printed at startup and authorize the connection when your client asks. Use `--mcp-port` if your client needs the same URL on every restart. You do not need an Umbod account. The same endpoint serves regular and administrator tools.

In a fresh Local installation with implicit simulation, filesystem access over MCP, SDK connector authoring, and agent diagnostic reporting are on by default. These defaults apply to both the launcher and configured services. You can turn each off in **Administration → System settings**. Saved overrides survive restarts. Turning off authoring does not unpublish connectors, and diagnostic reporting does not enable telemetry.

### Finish a downstream MCP setup

Ask your agent to find a public MCP server by name, or give it the public HTTPS endpoint. The agent fills in the endpoint, name, capability description, tool prefix and dedicated path. **Finish connector setup** opens the Administration wizard directly. Review the endpoint and choose a shared connection or **Personal sign-in**. Saving a shared connection checks access and discovers capabilities. You can edit the suggested details before saving. Enter credentials and complete OAuth only in the browser, never in chat.

The link expires after 15 minutes. You can cancel before registration. Once registered, reopening the link takes you to the saved connector. Your agent can confirm registration and whether the connector is shared or personal. Registration does not sign in individual users, publish the connector or grant tool access. Follow the [connector setup steps](../use/connectors.md) in Administration.

### Finish an SDK connector setup

For a new or published managed SDK connector, your agent can give you a **Finish connector setup** link to review settings, one or more HTTP targets, or both. Open it in the local workspace. Review the suggested settings, such as a workspace ID or region, and complete any missing required fields. Approved changes update saved values; omitted settings keep their current values.

Check each HTTPS destination before entering credentials. Depending on the target, choose no authentication, a Bearer token, OAuth 2.0 client credentials or named header tokens. Enter [credentials](operate.md#sdk-connector-http-credentials) only in Umbod, never in chat or connector source. If you explicitly requested a replacement, enter all required credentials again.

Choose **Save connection** or, for settings alone, **Save settings**. Umbod saves the reviewed changes together. If the offline check fails, correct the settings or retry later in the same current review before it expires. Saving does not test the service or grant tool access.

Before first publication you can save in stages, then choose **Publish** once setup is complete. For a published connector, even a credential rotation requires valid settings and every target to be configured. The previous configuration stays in use until approval succeeds. No publication step is needed. To [remove a binding](../use/connectors.md#remove-a-saved-http-destination), review removal separately.

The link expires after 15 minutes. Closing it leaves the request pending; **Cancel setup** prevents later approval. If another edit changes the target, review the current configuration before requesting another link. Local mode trusts processes on your computer, so use it only on a trusted workstation.

## Try it on Kubernetes instead

You need Docker, [kind](https://kind.sigs.k8s.io/), Helm 3, `kubectl`, and OpenSSL.

1. Create a cluster:

    ```bash
    kind create cluster --name umbod --wait 2m
    ```

2. Create the root secret:

    ```bash
    kubectl create secret generic umbod-secrets \
      --from-literal=UMBOD_ROOT_SECRET="$(openssl rand -hex 32)"
    ```

3. Use a matching chart and image release that supports `auto`. The chart defaults to Production with Auth0, so set both Local values:

    ```bash
    helm upgrade --install umbod \
      oci://ghcr.io/computerlovetech/charts/umbod \
      --version {{ release.chartVersion }} \
      --set existingSecret=umbod-secrets \
      --set config.profile=local \
      --set config.authentication.mode=auto \
      --set-string config.publicOrigins.site=http://localhost:3000 \
      --set-string config.publicOrigins.mcp=http://localhost:8011 \
      --wait --timeout 5m
    ```

4. Forward the workspace and the MCP endpoint. Run each command in its own terminal and keep both running:

    ```bash
    kubectl port-forward service/umbod-frontend 3000:3000
    ```

    ```bash
    kubectl port-forward service/umbod-mcp 8011:8011
    ```

**Check:** `helm test umbod --logs --timeout 2m` passes, and [http://localhost:3000](http://localhost:3000) opens the workspace.

## Local administrator identity

The launcher uses a simulated administrator named **Local mode** (`local@umbod.invalid`). For configured API and MCP services, select `UMBOD_PROFILE=local` and **omit** `UMBOD_AUTH` to get the same defaults. To test as a non-admin, set `UMBOD_ADMIN_AUTHENTICATION_SIMULATED_ADMIN=false` on both services, restart them and reconnect. Keep these endpoints private.

### Migrate configured services

- Remove retired `UMBOD_AUTH=dev` entries from shells, dotenv files, manifests and overrides. A blank value, `simulation` or `auto` is not a valid replacement. There is no development profile.
- For Helm, change the old `dev` mode to `config.authentication.mode=auto` with `config.profile=local`, including saved upgrade values. Only the chart understands `auto`: it omits the authentication variable. Do not set it in container environments.
- Keep the same persistent root secret, data, subject (default `local-test-user`), issuer (`urn:umbod:local`) and personal identity namespace (default `test:umbod-local`). Changing the display name or email does not require migrating ownership. Restart API and MCP together. Do not replace configured services with the launcher to perform an upgrade.
- For Production, select a real provider and configure [team sign-in](install.md). Explicit Local OIDC and disabled authentication (`none`) are integration settings, not simulated identities; neither grants simulated administrator access.

## Next

1. [Add a connector](../use/connectors.md) and grant a group access.
2. Add the MCP URL printed by `umbod local serve`, `http://127.0.0.1:8011/mcp` for Docker, or `http://localhost:8011/mcp` for the Kubernetes port-forward. See [Connect an agent](../use/connect-agents.md).

Agents on other machines cannot reach your `localhost`. For that, [install for a team](install.md).

## Remove the Kubernetes cluster

```bash
kind delete cluster --name umbod
```

This deletes all data in the cluster.
