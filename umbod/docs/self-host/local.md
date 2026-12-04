---
description: Try Umbod on your own computer with Python or Docker, or on a disposable Kubernetes cluster.
---

# Try it locally

## Run the app locally

Once this version is published to PyPI, run in a fresh Python 3.14 virtual environment:

```bash
pip install 'umbod=={{ release.sdkVersion }}'
umbod local serve
```

Older `umbod` versions contain the SDK, not the app. If you reuse an environment that contains the old SDK, uninstall the old `umbod` package before installing the app; do not upgrade it in place.

Open the workspace URL printed at startup. The **Local mode** workspace is for one user on this computer and does not require a team sign-in. The workspace and MCP endpoint listen on `127.0.0.1`. Do not expose either listener to the network or forward its port. Stop the app with Ctrl+C; local data is kept in `~/.umbod/local` unless you pass `--data-dir`.

Umbod tries port `8000` for the workspace and API and `8011` for MCP. If either default is already in use, Umbod picks a free port for that listener and prints the actual URLs once both are ready. Use `--ui-port` or `--mcp-port` to require a specific port; Umbod reports an error if that port is unavailable.

To [connect an agent locally](../use/connect-agents.md#in-local-mode), use the MCP endpoint printed at startup and authorize the connection when your client asks. Use `--mcp-port` if your client needs the same URL on every restart. You do not need an Umbod account. The same endpoint serves regular and administrator tools.

## Run one Docker container

The `umbod` image defaults to the same single-user workspace, API, and MCP endpoint as the Python package. It does not need Compose, Kubernetes, or a separate database. Use Docker Engine 28 or later, or a Docker Desktop version with an equivalent engine, on a trusted workstation.

Create a dedicated bridge once. Do not attach other applications to it:

```bash
docker network create --driver bridge \
  --opt com.docker.network.bridge.enable_icc=false \
  --opt com.docker.network.bridge.host_binding_ipv4=127.0.0.1 \
  umbod-local
```

Once this version is published, start Umbod:

```bash
docker run -d --name umbod-local --network umbod-local --stop-timeout 30 \
  -p 127.0.0.1:8000:8000 -p 127.0.0.1:8011:8011 \
  -v umbod-local:/data \
  ghcr.io/computerlovetech/umbod:{{ release.imageTag }}
```

Open [the workspace](http://127.0.0.1:8000) and connect your local agent to `http://127.0.0.1:8011/mcp`. Use `127.0.0.1` rather than `localhost`. If a port is already in use, publish the same replacement port on both sides of `-p`, add `--user 10001:10001` before the image name, and append `umbod local serve --container --data-dir /data --ui-port PORT --mcp-port PORT` with your chosen ports.

!!! warning "Local access only"
    This image does not require team sign-in. Keep both host ports bound to `127.0.0.1`, and do not use host networking, port forwarding, or a reverse proxy. Docker Desktop can let other containers reach host services via `host.docker.internal` even when direct bridge access is blocked. Run this only where you trust local processes and other container workloads. Use [the team deployment](install.md) for shared access.

Run `docker stop umbod-local && docker rm umbod-local` to remove the container. The `umbod-local` volume keeps the SQLite database, files, and generated root secret. Keep the volume when starting a replacement container, and back it up before upgrading.

To build from a checkout instead, run `docker build -f umbod/api/Dockerfile -t umbod:local .` from the repository root and use `umbod:local` in place of the release image.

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

3. Install the chart:

    ```bash
    helm upgrade --install umbod \
      oci://ghcr.io/computerlovetech/charts/umbod \
      --version {{ release.chartVersion }} \
      --set existingSecret=umbod-secrets \
      --set config.profile=local \
      --set config.authentication.mode=dev \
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

For configured deployments, including Helm and Docker Compose, `UMBOD_PROFILE=local` and `UMBOD_AUTH=dev` configure the workspace and both MCP surfaces to use the same simulated user. By default this user is an administrator. Set `UMBOD_ADMIN_AUTHENTICATION_SIMULATED_ADMIN=false` for both backends to test as a non-admin. This identity is not available in other profiles or authentication modes. Keep these development endpoints private. If you switch to OIDC locally, configure the real issuer and audience; Umbod does not fall back to simulated authentication.

## Next

1. [Add a connector](../use/connectors.md) and grant a group access.
2. Add the MCP URL printed by `umbod local serve`, or `http://localhost:8011/mcp` if you used the Kubernetes port-forward. See [Connect an agent](../use/connect-agents.md).

Agents on other machines cannot reach your `localhost`. For that, [install for a team](install.md).

## Remove the Kubernetes cluster

```bash
kind delete cluster --name umbod
```

This deletes all data in the cluster.
