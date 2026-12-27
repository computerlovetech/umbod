---
type: Software Module
title: Repository scripts
description: Backend pytest runner, README validation, release metadata checks, SDK version stamping and Codex plugin packaging.
---

# Files

- [README skill checks](../../skills/development/write-module-readme/SKILL.md) — Skill-owned README validation and post-edit checks.
- [run_tests.py](./run_tests.py) — Directory-targeted backend pytest runner with two workers by default, optional slow-phase reports and argument forwarding.
- [run_semgrep.sh](./run_semgrep.sh) — Runs shared Semgrep rules and, on full blocking scans, the Python test boundary check.
- [check_test_boundaries.py](./check_test_boundaries.py) — Checks imports, selected private reads, literal patches and static feed_run snippets; dynamic lookups and generated code need manual review.
- [release_versions.py](./release_versions.py) — Release version conversion and committed metadata validation.
- [stamp_sdk_version.py](./stamp_sdk_version.py) — SDK build-workspace stamping.
- [build_codex_plugin.py](./build_codex_plugin.py) — Generates credential-free deployment-specific Codex marketplaces and prints installation commands.
- [tests](./tests/) — CI selection and completion gates, pytest runner, README checks, release workflows, and Codex package-loader contracts.

# Operations

- [CI workflow](../../.github/workflows/umbod-ci.yml) — Change-selected validation and coordinated main image publication.
- [CI input filters](../../.github/ci-paths.yml) — Component and shared-input coverage for workflow job selection.

- [Release workflow](../../.github/workflows/umbod-release.yml) — Tag provenance, publication gates, artifact stamping, and production promotion.
- [Release skill](../../skills/development/release-umbod/SKILL.md) — Manual preparation, publication approval, verification, and partial-release recovery.
- [Website deployment](../../website/deployment.md) — Preview/production builds, version checks, and branch protection requirements.
- [Codex CLI installation](../docs/use/connect-agents.md) — Package installation, account authentication, connection verification, and lifecycle instructions.
- [Canonical integration skills](../../skills/integrations/README.md) — Source guidance distributed by agent-client packages.
