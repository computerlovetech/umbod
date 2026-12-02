---
description: Try Umbod on your own computer with pip or on a disposable Kubernetes cluster.
---

# Try it locally

## Run the app locally

Once a stable app release is available on PyPI, run in a fresh Python 3.14 virtual environment:

```bash
pip install umbod
umbod local serve
```

For a beta, pin `umbod` to the exact app version listed in the release announcement. Older `umbod` versions contain the SDK, not the app. If you reuse an environment that contains the old SDK, uninstall the old `umbod` package before installing the app; do not upgrade it in place.

Open the workspace URL printed at startup. The workspace uses the built-in Test User without a sign-in. The workspace and MCP endpoint listen only on `127.0.0.1`, and this setup is for evaluation only. Stop the app with Ctrl+C; local data is kept in `~/.umbod/local` unless you pass `--data-dir`.

To connect an agent, use the MCP endpoint printed at startup. See [Connect an agent](../use/connect-agents.md).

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

With `UMBOD_PROFILE=local` and `UMBOD_AUTH=dev`, the workspace and public MCP use the same simulated user as the administrator MCP endpoint when it is enabled. By default this user is an administrator. Set `UMBOD_ADMIN_AUTHENTICATION_SIMULATED_ADMIN=false` for both backends to test as a non-admin. This identity is not available in other profiles or authentication modes. Keep these development endpoints private. If you switch to OIDC locally, configure the real issuer and audience; Umbod does not fall back to simulated authentication.

## Next

1. [Add a connector](../use/connectors.md) and grant a group access.
2. Add `http://localhost:8011/mcp` to your agent as a remote HTTP MCP server. See [Connect an agent](../use/connect-agents.md).

Agents on other machines cannot reach your `localhost`. For that, [install for a team](install.md).

## Remove the Kubernetes cluster

```bash
kind delete cluster --name umbod
```

This deletes all data in the cluster.
