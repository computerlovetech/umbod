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
- [run.sh](./run.sh) — Disposable Kind runner; local/S3 checks with a shared nondefault preview limit from UMBOD_TEST_FILESYSTEM_PREVIEW_MAX_BYTES.
- [setup_s3_runtime.py](./setup_s3_runtime.py) — Test-only MinIO S3 storage, Secret, SDK bucket provisioning and in-cluster object inspection.
- [setup_personal_runtime.py](./setup_personal_runtime.py) — Verified-user runtime setup.
- [test_running_filesystem_disabled.py](../../api/live_runtime_tests/test_running_filesystem_disabled.py) — Off-state checks selected by the runner when UMBOD_TEST_FILESYSTEM_ENABLED=false.
- [values.yaml](./values.yaml) — Test-only deployment values; separate administrator MCP on pod port 8017 avoids secondary-worker ports.
- [connector](./connector/) — Runtime connector fixture.

# Verification boundaries

- [Repository runtime verification instructions](../../../AGENTS.md#apimcp-runtime) — Kind is required for API and MCP application changes.
- [Test-only values](./values.yaml) — Fixtures, SDK credentials and bootstrap scripts stay outside published charts and application images.
- [Upload and preview live coverage](../../api/live_runtime_tests/test_running_filesystem_uploads.py) — Shared browser/MCP preview configuration, read boundaries and unrestricted full downloads.
- [Personal OAuth setup live coverage](../../api/live_runtime_tests/test_running_personal_oauth_setup.py) — Endpoint access, metadata-only readiness, and automatic client proposals.
- [Private MCP fixture run](./run.sh) — From the repo root: `UMBOD_TEST_MCP_PRIVATE_NETWORK=true bash umbod/tests/kind-runtime/run.sh` exercises the RFC1918 fixture alias.
- [Personal OAuth execution live coverage](../../api/live_runtime_tests/test_running_personal_mcp_execution.py) — Shared confidential registrations and owner isolation across workers.
- [Filesystem-off run](./run.sh) — From the repo root: `UMBOD_TEST_FILESYSTEM_ENABLED=false bash umbod/tests/kind-runtime/run.sh` installs with `config.filesystem.enabled=false`, leaves out the tests that need the filesystem, and runs the [off-state coverage](../../api/live_runtime_tests/test_running_filesystem_disabled.py) in the verified-user stage: no filesystem tools or resources on either MCP worker, `404` from the file API on either API worker, and a connector tool call that still succeeds. The default is `true`; it cannot be combined with `UMBOD_TEST_CONTENT_BACKEND=s3`.
- [S3 live coverage](../../api/live_runtime_tests/test_running_filesystem_s3.py) — Real-network multipart, publication, worker independence and immutable object checks.
- [Administrator MCP live coverage](../../api/live_runtime_tests/test_running_mcp_administrator_hosting.py) — Verified admin success, public exclusion and member denial; UMBOD_TEST_ADMIN_MCP_URL overrides the default separate endpoint.
- [Analytics live coverage](../../api/live_runtime_tests/test_running_telemetry_analytics.py) — Administrator HTTP counts over ingested logs, exact filters, grouping and UTC buckets.
