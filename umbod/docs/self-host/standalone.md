---
description: Preserve data from a split Compose installation and choose a fresh Local workspace or a planned migration to Kubernetes.
---

# Migrate from split Compose

**The new Compose file starts a separate Local workspace. It does not upgrade or import your installation.** The split frontend, API and MCP services, PostgreSQL and shared-MCP overrides, sign-in proxy, Traefik routing and environment-driven Compose deployment are retired.

## Preserve the existing installation

Before changing the checkout or cutting over:

1. Retain the old checkout, Compose files and overrides, project name, image versions and configuration, including private `.env` files. Keep secrets out of logs and version control.
2. Schedule downtime and stop writes. Take consistent backups of the application database, analytics and uploaded files, including any external PostgreSQL database or object store. The old `umbod` project normally used `umbod-data` at `/app/data`; bundled PostgreSQL used a separate volume. Check the actual project and mounts rather than assuming default names.
3. Securely preserve the **original matching `UMBOD_ROOT_SECRET`** and verify you can restore the backups in isolation. Keep the originals for rollback. Never attach the old data to a new Local volume or start it with a newly generated secret.

## Start fresh on a trusted workstation

Follow [Try it locally](local.md) or [build the checkout](https://github.com/computerlovetech/umbod/blob/main/umbod/README.md#run-local-mode-from-this-checkout). Checkout Compose runs one Local Standalone service in project `umbod-local-dev`. Its `local-data` volume at `/data` is separate from the old stack, the nightly Docker volume `umbod-local` and Python's `~/.umbod/local`.

The old workspace on `localhost:3010`, API on `localhost:18010` and separate administrator endpoint on `localhost:8013` no longer apply. Docker uses `http://127.0.0.1:8000` for the workspace and API and `http://127.0.0.1:8011/mcp` for both regular and administrator tools. Reconnect and authorize your client.

Docker needs both ports free. Check `docker ps` and host listeners first. The legacy project may still own `8011`. If you operate that stack and have verified backups and approved downtime, use `docker compose stop` from the **original checkout with the original project and file options**. This preserves containers and volumes. Otherwise leave it running and use a different workstation or the Python launcher with automatic port selection. Do not widen port bindings or expose Local through a gateway.

## Move a shared installation to Kubernetes

Use [Helm on Kubernetes](install.md) with the Production profile, real sign-in, HTTPS and persistent secrets. Standalone supports SQLite or PostgreSQL; Cluster requires external PostgreSQL and S3-compatible file storage. Neither topology imports existing data.

Plan and test a restore with the original secret, database, files and identity settings before switching traffic. Review [database migrations and upgrade requirements](operate.md#application-database-migrations) and [file migration](s3.md#migrate-existing-files). Keep old writers stopped during cutover. Verify sign-in, saved credentials, file access and agent authorization before reopening access.
