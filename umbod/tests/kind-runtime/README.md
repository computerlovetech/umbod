---
type: Software Module
title: Kind runtime verification
description: Disposable-cluster runner and fixtures for serial API and MCP service integration checks.
---

# Files

- [bootstrap.py](./bootstrap.py) — Runtime setup.
- [check_secret_logs.py](./check_secret_logs.py) — Secret-log checks.
- [check_telemetry_logs.py](./check_telemetry_logs.py) — Telemetry-log checks.
- [check_analytics.py](./check_analytics.py) — In-cluster analytical read-after-export and application database isolation checks.
- [personal_fixture.py](./personal_fixture.py) — Personal authentication fixture with controlled public/basic/post registration modes.
- [test_personal_fixture.py](./test_personal_fixture.py) — Local registration, credential authentication and refresh contract checks.
- [run.sh](./run.sh) — Disposable Kind runner; builds images by default or reuses tagged local images by full ID with `--prebuilt-images`.
- [test_run.py](./test_run.py) — Runner checks for test selection, image selection, readiness profiles, and failure timing through cleanup.
- [Cluster lifecycle](./cluster_lifecycle.sh) — Tracks disposable clusters under the runner lock and recovers only matching ownership markers.
- [Lifecycle tests](./test_cluster_lifecycle.py) — Recovery, partial creation, name reuse and retained clusters.
- [Readiness](./wait_for_forwards.py) — Concurrent health probes with a shared deadline and port-forward process checks.
- [Readiness tests](./test_wait_for_forwards.py) — Deadline, process failure, TLS and worker restart coverage.
- [Target selection](./select_tests.py) — Collects matching stages for `--feature`, `--test` and `--stage` before cluster creation.
- [Selection tests](./test_select_tests.py) — Stage discovery, node selection and invalid targets.
- [Two-replica runner](./test-replicas.sh) — Runs with disposable PostgreSQL and MinIO through the Helm install test's `--replica-test` option.
- [Cross-Pod checks](./verify_replicas.py) — MCP visibility, cross-Pod uploads and restart recovery.
- [OAuth failover](./verify_replica_oauth.py) — Starts Personal sign-in on one Pod, finishes on the survivor and checks replay rejection on the replacement.
- [setup_s3_runtime.py](./setup_s3_runtime.py) — Test-only MinIO S3 storage, Secret, SDK bucket provisioning and in-cluster object inspection.
- [setup_personal_runtime.py](./setup_personal_runtime.py) — Verified-user runtime setup.
- [MCP exposure runner](./mcp_exposure.py) — Switches signed API and MCP processes together for deferred and codemode tests, keeping the same pod, containers and port-forwards.
- [values.yaml](./values.yaml) — Deploys the test suite with stateful MCP, raw analytics archiving, and a separate administrator endpoint.
- [connector](./connector/) — Runtime connector fixture.

# Verification boundaries

- [Live test stages](../../api/live_runtime_tests/conftest.py) — Required pytest markers select feature tests for each identity and tool exposure stage.
- [Wall-time profiling](./run.sh) — Runs report phase timings and slow tests. Kind uses two-second readiness probes by default; `--standard-readiness` restores chart defaults.

- [Repository runtime verification instructions](../../../AGENTS.md#apimcp-runtime) — Kind is required for API and MCP application changes.
- [Test-only values](./values.yaml) — Fixtures, SDK credentials and bootstrap scripts stay outside published charts and application images.
- [Upload and preview live coverage](../../api/live_runtime_tests/filesystem/test_uploads.py) — Shared browser/MCP preview configuration, read boundaries and unrestricted full downloads.
- [Personal OAuth setup live coverage](../../api/live_runtime_tests/personal/test_oauth_setup.py) — Endpoint access, metadata-only readiness, and automatic client proposals.
- [Private MCP fixture run](./run.sh) — From the repo root: `UMBOD_TEST_MCP_PRIVATE_NETWORK=true bash umbod/tests/kind-runtime/run.sh` exercises the RFC1918 fixture alias.
- [Personal OAuth execution live coverage](../../api/live_runtime_tests/personal/test_mcp_execution.py) — Shared confidential registrations and owner isolation across workers.
- [S3 live coverage](../../api/live_runtime_tests/filesystem/test_s3.py) — Real-network multipart, publication, worker independence and immutable object checks.
- [Administrator MCP live coverage](../../api/live_runtime_tests/mcp/test_administrator_hosting.py) — Verified admin success, public exclusion and member denial; UMBOD_TEST_ADMIN_MCP_URL overrides the default separate endpoint.
- [Analytics live coverage](../../api/live_runtime_tests/telemetry/test_telemetry_analytics.py) — Administrator HTTP counts over ingested logs, exact filters, grouping and UTC buckets.
