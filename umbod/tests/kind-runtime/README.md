---
type: Software Module
title: Kind runtime verification
description: Disposable-cluster runner and fixtures for serial API and MCP service integration checks.
---

# Files

- [bootstrap.py](./bootstrap.py) — Runtime setup.
- [check_secret_logs.py](./check_secret_logs.py) — Secret-log checks.
- [check_telemetry_logs.py](./check_telemetry_logs.py) — Telemetry-log checks.
- [check_analytics.py](./check_analytics.py) — In-cluster receipt ownership, projection, backfill and application database isolation checks.
- [personal_fixture.py](./personal_fixture.py) — Personal authentication fixture with controlled public/basic/post registration modes.
- [test_personal_fixture.py](./test_personal_fixture.py) — Local registration, credential authentication and refresh contract checks.
- [run.sh](./run.sh) — Disposable Kind runner; builds images by default or reuses tagged local images by full ID with `--prebuilt-images`.
- [test_run.py](./test_run.py) — Runner checks for test selection, image selection, readiness profiles, and failure timing through cleanup.
- [Cluster lifecycle](./cluster_lifecycle.sh) — Tracks disposable clusters under the runner lock and recovers only matching ownership markers.
- [Lifecycle tests](./test_cluster_lifecycle.py) — Recovery, partial creation, name reuse and retained clusters.
- [Readiness](./wait_for_forwards.py) — Concurrent health probes with a shared deadline and port-forward process checks.
- [Readiness tests](./test_wait_for_forwards.py) — Deadline, process failure, and TLS coverage.
- [Target selection](./select_tests.py) — Collects matching stages for `--feature`, `--test` and `--stage` before cluster creation.
- [Selection tests](./test_select_tests.py) — Stage discovery, node selection and invalid targets.
- [Two-replica runner](./test-replicas.sh) — Runs with disposable PostgreSQL and MinIO through the Helm install test's `--replica-test` option.
- [Cross-Pod checks](./verify_replicas.py) — MCP visibility, Activity reads, cross-Pod uploads and restart recovery.
- [OAuth failover](./verify_replica_oauth.py) — Starts Personal sign-in on one Pod, finishes on the survivor and checks replay rejection on the replacement.
- [setup_s3_runtime.py](./setup_s3_runtime.py) — Test-only MinIO S3 storage, Secret, SDK bucket provisioning and in-cluster object inspection.
- [setup_personal_runtime.py](./setup_personal_runtime.py) — Verified-user runtime setup.
- [Installed connector fixture](./setup_installed_runtime.py) — Builds test-only wheels and prepares inert distribution trees for the derived core image.
- [Workspace deletion helpers](../../api/live_runtime_tests/support/deletion.py) — Authenticated cleanup and cross-worker browser approval for administrator actions.
- [Live tool exposure](../../api/live_runtime_tests/support/exposure.py) — Changes connector discovery through the admin API and checks running MCP workers.
- [values.yaml](./values.yaml) — Deploys the test suite with raw analytics archiving and a separate administrator endpoint.
- [connector](./connector/) — Test-only managed echo source and packaging metadata.
- [Derived test image](./Dockerfile) — Copies prepared distribution data into an isolated location without installing packages.

# Verification boundaries

- [Live test stages](../../api/live_runtime_tests/conftest.py) — Required pytest markers select feature tests for each identity and tool exposure stage.
- [Installed stage](./run.sh) — `--stage installed` verifies authenticated selection, helper and icon changes, then withdrawal across ordinary Helm upgrades.
- [Installed lifecycle tests](../../api/live_runtime_tests/connectors/sdk/test_installed.py) — Verify publication with authoring disabled, pinned execution until explicit review and switch, and withdrawal after omission.
- [Wall-time profiling](./run.sh) — Runs report phase timings and slow tests. Kind uses two-second readiness probes by default; `--standard-readiness` restores chart defaults.

- [Repository runtime verification instructions](../../../AGENTS.md#apimcp-runtime) — Kind is required for API and MCP application changes.
- [Test-only values](./values.yaml) — Fixtures, SDK credentials and bootstrap scripts stay outside published charts and application images.
- [Upload and preview live coverage](../../api/live_runtime_tests/filesystem/test_uploads.py) — Shared browser/MCP preview configuration, read boundaries and unrestricted full downloads.
- [Personal OAuth setup live coverage](../../api/live_runtime_tests/personal/test_oauth_setup.py) — Endpoint access, metadata-only readiness, and automatic client proposals.
- [Private MCP fixture run](./run.sh) — From the repo root: `UMBOD_TEST_MCP_PRIVATE_NETWORK=true bash umbod/tests/kind-runtime/run.sh` exercises the RFC1918 fixture alias.
- [Personal OAuth execution live coverage](../../api/live_runtime_tests/personal/test_mcp_execution.py) — Shared confidential registrations and owner isolation across workers.
- [S3 live coverage](../../api/live_runtime_tests/filesystem/test_s3.py) — Real-network multipart, publication, worker independence and immutable object checks.
- [SDK HTTP binding coverage](../../api/live_runtime_tests/connectors/sdk/test_connector_drafts.py) — Signed MCP removal, browser approval across workers, receipt recovery and reviewed workspace edits.
- [Administrator skill source coverage](../../api/live_runtime_tests/mcp/test_administrator_skills.py) — Signed discovery, setup cancellation and deletion receipt recovery across MCP and browser workers.
- [Provider group mappings](../../api/live_runtime_tests/authentication/test_provider_group_mappings.py) — Signed access checks, cross-worker browser reset and MCP receipt recovery before mapping bootstrap.
- [Administrator MCP live coverage](../../api/live_runtime_tests/mcp/test_administrator_hosting.py) — Verified admin access, public exclusion, member denial and cross-worker deletion receipts for connectors, groups and shared namespaces.
- [Analytics live coverage](../../api/live_runtime_tests/telemetry/test_telemetry_analytics.py) — Dashboard Activity over authenticated exports, normalization and exclusion of unowned records.
