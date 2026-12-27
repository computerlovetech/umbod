# Package reviewed connector source

A package delivers inert source data, not execution authority. Use the same [connector contract](sdk-connector.md) as an MCP draft. Never install a connector into the host environment, declare an entry point or load a factory.

## Prepare a directory

Use an existing project with a static name and version, Hatchling as the build backend and exactly one constrained, unconditional `umbod-sdk` runtime requirement. Keep development tools separate. Preview `umbod-sdk connectors init --name labels --directory labels --project PATH`. Review the complete source, descriptor and metadata changes before repeating with `--apply`. If files changed or conflict, inspect them and preview again; do not force replacement.

Keep one connector in each `src/<directory>/connector.py`. For example, the [label connector](sdk-examples.md) starts with this declaration; include its check and tool in the same entry:

```python
from umbod_sdk.connectors import ConfigurationCheckResult, Connector
from umbod_sdk.connectors.http import HttpContext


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

Repeat initialization with distinct names and directories. Check the project-root `umbod-sources.json`: version 1, one to sixteen entries in `connectors`, each with a `directory` and explicit `files` including `connector.py`. Add every helper, text asset and optional `icon.svg` to its own file list. Hatchling wheel packages include each `src/<directory>`; wheel `extra-metadata` maps the descriptor name to itself.

## Check the artifact

Run `umbod-sdk connectors check --project PATH` against the installed SDK. Select `--sdk-version VERSION` for an explicit offline version or `--target RELEASE` for published image metadata. Missing or inconsistent version evidence is a blocker. This does not execute source or establish sandbox compatibility.

Follow [offline validation](sdk-testing.md) for both the project and an independently built wheel. Build only trusted projects with standard tools. Materialize the wheel without dependencies outside import paths. Verify that `RECORD` covers the descriptor at `<distribution>.dist-info/extra_metadata/umbod-sources.json` and all declared files. Hand off the verified directory identities and digests, not executable installation instructions.
