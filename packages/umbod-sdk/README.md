# Umbod Connector SDK

Write a connector once. Deliver its files through administrator MCP or package them in a wheel for operator selection. Both routes run verified revisions in Monty. Installing the SDK does not install a connector or grant network access.

## Package

Canonical `umbod-v` tag pushes publish the SDK first, followed by the app, all three images, and the Helm chart at the same release version. Only stable three-component versions and `-beta.N` prereleases without leading zeros are accepted; PyPI uses PEP 440 beta spelling. The tag commit must be on `main` with successful exact-commit main-push CI. Published versions cannot be overwritten. Desktop releases remain independent.

Use Python 3.14 and `pip install umbod-sdk` in your development environment. The separate `umbod` package runs the app and provides the offline host validator.

If you previously used `umbod` as the SDK, change that dependency to `umbod-sdk` and rebuild your environment. If you reuse the environment, uninstall the old `umbod` SDK before installing `umbod-sdk`; uninstalling it afterward can remove files shared by both distributions. Your `umbod_sdk` imports stay the same.

The SDK wheel includes the connector-authoring skill at `umbod_sdk/skills/draft-agent-connector/` (`SKILL.md` and its source and packaging references). The `umbod-sdk skills` CLI lists bundled skills and installs a named skill or all bundled skills into a selected harness. Claude uses `.claude/skills/`; Codex and the shared agents convention use `.agents/skills/`. Installations default to the current project, with options for a different project or the user's home directory. Existing skill directories require explicit replacement. The CLI does not install skills automatically.

## Create a connector

Start with an existing Hatchling project. Give it a static name, version and exactly one runtime requirement: an unconditional, version-constrained `umbod-sdk`. Do not add entry points, build hooks or guest dependencies. Keep test tools separate.

```bash
umbod-sdk connectors init --name my-connector --directory my_connector
umbod-sdk connectors init --name my-connector --directory my_connector --apply
umbod-sdk connectors check
```

Preview before applying. Review the entry in `src/my_connector/connector.py`, the project descriptor `umbod-sources.json` and Hatchling wheel metadata. Use `--project PATH` on SDK commands to select a different project. Repeat with a distinct ID and directory for another connector. Inspect partial changes after an interrupted write; never overwrite another author's work.

## Declare capabilities

The module-level `connector` owns the check and handlers. This declaration from the [complete label connector](src/umbod_sdk/skills/draft-agent-connector/references/sdk-examples.md) requires a non-secret string setting:

```python
from umbod_sdk.connectors import Connector


connector = Connector(
    id="labels",
    name="Labels",
    description="Format inventory labels offline.",
    capability_description="Create a label from a stock number.",
    configuration={
        "type": "object",
        "properties": {"prefix": {"type": "string", "minLength": 1}},
        "required": ["prefix"],
        "additionalProperties": False,
    },
)
```

Add one offline check and at least one tool, prompt or resource in the same file. Ordinary tools can infer inputs from typed parameters with descriptions or accept an explicit schema. Declare only the hidden keywords you need. Return raw JSON or a typed business failure, not an MCP response. See the [authoring contract](src/umbod_sdk/skills/draft-agent-connector/references/sdk-connector.md), [HTTP boundary](src/umbod_sdk/skills/draft-agent-connector/references/sdk-http.md) and [failure guidance](src/umbod_sdk/skills/draft-agent-connector/references/sdk-errors.md).

## Verify and deliver

- `umbod-sdk connectors check` checks project structure, declared files, wheel inclusion settings and dependency compatibility with the installed SDK. Use `--sdk-version VERSION` for another known version or `--target RELEASE` for a registry metadata check against synchronized core and builder images. Missing or conflicting labels cannot establish compatibility. Neither mode imports the connector or builds a wheel.
- [Validate offline](src/umbod_sdk/skills/draft-agent-connector/references/sdk-testing.md) with the host for the intended environment. From a separate working tree, run `umbod connectors validate-sources --project PATH` with an absolute path outside Python import paths. Compare the project with the unpacked wheel using `umbod connectors validate-sources --dist-info PATH`. The wheel descriptor belongs at `<distribution>.dist-info/extra_metadata/umbod-sources.json`. These checks do not prove live connectivity or activate the connector.
- For MCP, open `umbod://admin/sdk-connectors/authoring` and submit the entry text and all extras for one directory. For [package delivery](../../umbod/docs/extend/build-a-connector.md), copy validated wheel data into a trusted derived core image outside import paths and select the declared directories. Identical bundles share a digest, not a deployment identity, credentials or grants.
