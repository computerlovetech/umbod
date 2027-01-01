<p align="center">
  <a href="https://umbod.ai">
    <img src="website/public/umbod-logo-white-background.svg" alt="Umbod logo" width="88" height="88">
  </a>
</p>

<h1 align="center">Umbod</h1>

[![umbod CI](https://github.com/computerlovetech/umbod/actions/workflows/umbod-ci.yml/badge.svg?branch=main)](https://github.com/computerlovetech/umbod/actions/workflows/umbod-ci.yml)
[![codecov](https://codecov.io/gh/computerlovetech/umbod/branch/main/graph/badge.svg)](https://codecov.io/gh/computerlovetech/umbod)

<p align="center"><strong>Manage agent access and collaboration. On your own infrastructure.</strong></p>

<p align="center">
  <a href="https://umbod.ai">Website</a> ·
  <a href="https://umbod.ai/docs/">Documentation</a> ·
  <a href="https://discord.gg/Njy4GnurpE">Discord</a>
</p>

Connect your internal APIs and MCP servers to the agents your teams use. Umbod gives you one place to configure connectors, publish tools, and control access by group—all running on your own infrastructure.

- **Connect once.** Connect existing MCP servers or build custom integrations with the Umbod SDK.
- **Control access.** Decide which groups can use which tools through a shared administration interface.
- **Share files.** Upload files and share individual files or folders with registered groups or users already observed by Umbod.
- **Keep your choice of agent.** Keep connectors and access rules independent of your agent vendor.

## Get started

From a clone, use Docker Engine 28+ and Compose v2 on a trusted workstation. Follow the [checkout preflight](umbod/README.md#run-local-mode-from-this-checkout) first, especially if you have an [older Compose installation](umbod/docs/self-host/standalone.md).

```bash
cd umbod
docker compose up --build
```

Open [the workspace](http://127.0.0.1:8000) and authorize your local agent at `http://127.0.0.1:8011/mcp`. Press Ctrl+C to stop. The project volume keeps your data and generated secret.

Without a checkout, see [Docker, pip and uv options](https://umbod.ai/docs/self-host/local/). Once the app version below is available on PyPI, you can use a fresh Python 3.14 virtual environment:

```bash
python -m pip install 'umbod==0.2.0b5'
umbod local serve
```

Older `umbod` releases contain the SDK, not the app. Open the workspace URL printed at startup. The app runs in **Local mode** on your computer without a team sign-in. To connect an agent, use the printed MCP URL and authorize the connection in your client. The separate `umbod-sdk` package is for connector authors.

For integration tests, run the [Kind and Helm runtime suite](umbod/README.md#integration-and-production). For shared access, [install with Helm on Kubernetes](https://umbod.ai/docs/self-host/install/).

### Try it on Kubernetes

Try Umbod on a local Kubernetes cluster. You’ll need [Docker](https://docs.docker.com/get-docker/), [kind](https://kind.sigs.k8s.io/), [kubectl](https://kubernetes.io/docs/tasks/tools/), [Helm 3](https://helm.sh/docs/intro/install/), and OpenSSL.

Create the cluster and a Secret for Umbod, then install it. Keep the Secret unchanged when upgrading.

```bash
kind create cluster --name umbod --wait 2m
kubectl --context kind-umbod create secret generic umbod-secrets \
  --from-literal=UMBOD_ROOT_SECRET="$(openssl rand -hex 32)"

helm upgrade --install umbod \
  oci://ghcr.io/computerlovetech/charts/umbod \
  --version 0.2.0-beta.5 \
  --kube-context kind-umbod \
  --set existingSecret=umbod-secrets \
  --set config.profile=local \
  --set config.authentication.mode=auto \
  --set-string config.publicOrigins.site=http://localhost:3000 \
  --wait --timeout 5m

kubectl --context kind-umbod port-forward \
  service/umbod-frontend 3000:3000
```

Open **[localhost:3000](http://localhost:3000)**. Keep the port-forward running while you explore.

This setup uses a simulated Local administrator. Use a private, disposable cluster and a chart that supports Local `auto`. For a shared cluster, follow the [installation guide](https://umbod.ai/docs/self-host/install/) to set up sign-in, HTTPS, and persistent storage.

## Give your agents something to work with

1. **Add a connector.** Use an SDK connector for an internal API, or register an existing MCP server.
2. **Publish its tools.** Configure the connector and choose the tools to make available.
3. **Grant access.** Set group permissions, then connect a compatible MCP client.

Need a custom integration? **[Build a connector →](https://umbod.ai/docs/extend/build-a-connector/)**

## Explore the docs

| | |
| --- | --- |
| [Try it locally](https://umbod.ai/docs/self-host/local/) | Run the Local workspace with Docker, pip or uv. |
| [Install for a team](https://umbod.ai/docs/self-host/install/) | Set up sign-in, HTTPS, and storage on a shared cluster. |
| [Codex CLI plugin](umbod/docs/use/connect-agents.md) | Install Umbod's MCP connection and the `run-diagnostics` and `create-sdk-connector` skills through a local marketplace. |
| [Files](https://umbod.ai/docs/use/files/) | Upload, share, and access files through the workspace or MCP. |
| [Architecture](https://umbod.ai/docs/self-host/operate/) | Understand the services, data flow, and storage. |
| [Configuration](https://umbod.ai/docs/self-host/install/) | Configure authentication, public origins, and persistence. |
| [Helm reference](https://umbod.ai/docs/reference/helm-values/) | Find chart settings and defaults. |

## Project status

Umbod is in **early beta**. Connector administration, tool publication, group permissions, file uploads and direct file sharing, and Helm installation are available today. The Helm chart defaults to one core replica with SQLite. Before upgrading, [back up the database and stop old writers](https://umbod.ai/docs/self-host/operate/).

Try it with an integration your team actually needs. [Report an issue](https://github.com/computerlovetech/umbod/issues) or [join the conversation on Discord](https://discord.gg/Njy4GnurpE).

## Feature roadmap

**Legend:** ✅ Complete · 🚧 In progress · ⬜ Planned · 🟢 Stable · 🟡 Evolving · ⚪ Not assessed

| Feature | Delivery | Stability | Scope |
| --- | :---: | :---: | --- |
| Connector administration | ✅ Complete | 🟡 Evolving | Configure, publish, and unpublish registered connectors from the admin UI. |
| Dynamic MCP tool publication | ✅ Complete | 🟡 Evolving | Reconcile connector tools into the running MCP server without restarting it. |
| SDK connectors | ✅ Complete | 🟡 Evolving | Author sandboxed tools with the SDK and configure approved HTTPS targets. |
| Downstream MCP connectors | ✅ Complete | 🟡 Evolving | Register downstream MCP servers and expose their tools through Umbod. |
| Group permissions | ✅ Complete | 🟡 Evolving | Manage group-level access to MCP tools from the admin UI. |
| Authentication and deployment profiles | ✅ Complete | 🟡 Evolving | Run Local or Production on standalone or cluster infrastructure. |
| Helm chart for Kubernetes | ✅ Complete | 🟡 Evolving | Install and configure Umbod on Kubernetes using Helm. |
| File uploads and sharing | ✅ Complete | 🟡 Evolving | Store files locally or in S3 and share files or folders with registered groups or observed users, with optional recursive folder permissions. |
| Connector-backed filesystem resources | ⬜ Planned | ⚪ Not assessed | Extend the filesystem to connector-backed resources. |
| Connector capability-description overrides | ✅ Complete | 🟡 Evolving | Override or restore connector-level capability descriptions through the admin UI or administrator MCP tools. |
| Individual tool-description overrides | ⬜ Planned | ⚪ Not assessed | Override individual published tool descriptions from the admin UI. |
| Configurable tool invocation policies | ✅ Complete | 🟡 Evolving | Set tool invocation to `direct` or `ask` for approval; activation and group permissions control access separately. |
| Agent diagnostic playbooks and self-reporting | ✅ Complete | 🟡 Evolving | Provide diagnostic playbook resources, the `run_diagnostics` prompt, and the `report_diagnostic` tool for agent self-reports. |
| Agent feedback tools | ⬜ Planned | ⚪ Not assessed | Extend agent feedback and diagnostics with tools such as `give_feedback` and `self_diagnose`. |
| Per-connector runtime logging configuration | ⬜ Planned | ⚪ Not assessed | Configure logging levels independently for each connector at runtime. |
| OTLP-compatible HTTP collector | ✅ Complete | 🟡 Evolving | Receive authenticated logs, metrics, and traces over OTLP/HTTP using JSON or protobuf, with gzip support; opt-in, without gRPC. |
| Personal downstream MCP connections | ✅ Complete | 🟡 Evolving | Let users authorize their own downstream accounts through OAuth for administrator-approved MCP servers. |
| Administrator MCP configuration tools | ✅ Complete | 🟡 Evolving | Configure existing connectors through administrator-only MCP tools; connector creation and publication remain separate. |
| Dashboard activity | ✅ Complete | 🟡 Evolving | Review your agents’ activity, or all users’ activity as an administrator. |

## Image channels

Successful pushes to `main` publish core, frontend, and connector-builder images to GHCR under `nightly` and `main-<commit SHA>` tags. `nightly` moves to the latest successful build; it does not automatically update running Kubernetes Pods. SHA-tagged builds are retained for 30 days, so use versioned beta or stable releases for long-lived installations. Canonical `umbod-v` tag pushes publish `umbod-sdk` and `umbod` to PyPI, then all three versioned images and the Helm chart at one synchronized version, only from main commits with successful exact-commit push CI.

## Contributing

See the [development guide](umbod/README.md) for local setup and checks.

- [`umbod/`](umbod/README.md) — API, MCP server, admin interface, and Helm chart.
- [`packages/umbod-sdk/`](packages/umbod-sdk/README.md) — Python SDK for connector authors.
- [`website/`](website/README.md) — Landing page and documentation publishing.

Built at [Computerlove](https://computerlove.tech).

---

*Umbod takes its name from Old Norse **umboð**: a mandate to act on another’s behalf.*

*Our theme song: [MMMBop by Hanson](https://www.youtube.com/watch?v=NHozn0YXAeE).*
