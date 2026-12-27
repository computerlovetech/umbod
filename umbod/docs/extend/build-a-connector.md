---
description: Author one sandboxed connector and deliver its source through MCP or a wheel.
---

# Build a connector

Use the same SDK source for both delivery routes. An administrator can submit a shared draft through MCP. An operator can select directories from an unpacked wheel. Neither route imports connector code into Umbod. Both run the verified active revision in Monty.

## Create a project

Use Python 3.14, [uv](https://docs.astral.sh/uv/) and the SDK CLI installed independently of your project. The separate `umbod` CLI provides the host validator.

```bash
uv tool install --python 3.14 --prerelease allow umbod-sdk
```

Start in a directory with a Hatchling `pyproject.toml`:

```toml
[project]
name = "my-connectors"
version = "0.1.0"
dependencies = ["umbod-sdk>={{ release.sdkVersion }}"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
```

Declare exactly one unconditional version-constrained SDK requirement, compatible with the intended runtime. No extras, markers, direct URLs, dynamic dependencies, entry points or build hooks. Keep test tools separate. The sandbox does not install third-party libraries.

## Scaffold and check

```bash
umbod-sdk connectors init --name my-connector --directory my_connector
umbod-sdk connectors init --name my-connector --directory my_connector --apply
umbod-sdk connectors check
```

The first command only previews. Review the source, descriptor and project changes before applying. Use `--project PATH` to select another project. If the destination conflicts or a write fails, inspect the files and preview again before proceeding.

Edit `src/my_connector/connector.py`. Keep one module-level `connector`, one offline check and at least one tool, prompt or resource. Use the [SDK reference](https://github.com/computerlovetech/umbod/blob/main/packages/umbod-sdk/src/umbod_sdk/skills/draft-agent-connector/references/sdk-connector.md) for typed input inference, explicit nested schemas, handler defaults and result validation. For network access, declare [HTTP targets](sdk-connector-http.md), not credentials. Working with an agent? Run `umbod-sdk skills install draft-agent-connector --harness agents`.

Repeat initialization with a distinct ID and directory for each additional connector. Add helpers, assets and an optional `icon.svg` to the corresponding file list in the project-root `umbod-sources.json`. Hatchling wheel packages must explicitly include each `src/<directory>`. Other inert `src` packages may remain in the project; they do not declare connectors or provide sandbox imports. Wheel `extra-metadata` maps `umbod-sources.json` to itself.

Run `umbod-sdk connectors check` again after edits. It checks project structure, declared files and wheel inclusion settings against the installed SDK, not a built artifact. Use `--sdk-version VERSION` for an explicit offline version or `--target {{ release.imageTag }}` to check the published core and builder SDK labels. Missing or conflicting labels cannot confirm compatibility. No image layers are downloaded.

## Validate SDK sources offline

Run the host validator in the intended environment, from a separate working tree. Use absolute POSIX paths outside Python import paths, without symlinked components. Select **one** input per invocation:

- `umbod connectors validate-sources --project PATH` reads the project and its declared directories under `src/`.
- `umbod connectors validate-sources --dist-info PATH` reads one unpacked distribution. Point it at the actual `.dist-info` directory, not the wheel, source directory or image.

Only offline Monty loads connector source. Validation does not execute build hooks, call handlers, test credentials, publish or activate anything. Check every directory’s digest, SDK version, validation profile, manifest version and diagnostics. A failed or inconclusive check blocks delivery.

- In `.dist-info`, provide valid `METADATA` matching the distribution name and version, plus `extra_metadata/umbod-sources.json` (64 KiB each). The JSON object has exactly two fields: integer `version` set to 1 and `connectors`, an array of 1–16 objects. Each has only `directory` and `files`. Use unique directories and connector IDs.
- Each `directory` names a sibling of `.dist-info`, matching `[A-Za-z][A-Za-z0-9_]{0,63}`. The `files` array lists `connector.py` exactly once and up to 15 extras. Include the descriptor and every listed file in `RECORD` (1 MiB maximum) using distribution-relative paths. Use recorded sizes and SHA-256 digests, regular files and no symlinks, hardlinks or traversal. Umbod does not collect files recursively.
- The optional `icon.svg` counts as an extra. Use a static SVG with namespace, positive-size `viewBox`, simple geometry and literal colors, at most 16 KiB, 128 elements and depth eight. No scripts, links, styles, external references or alternate filenames. An icon-only edit requires revision review.
- Keep all declarations in the nonblank entry. Import helpers by their bare module names, without shadowing Python, SDK or sandbox names. Except for `icon.svg`, extras must match `[A-Za-z][A-Za-z0-9_]*\.(py|txt|json)`, at most 64 characters. Avoid case-insensitive duplicates and device names. Read text assets under read-only `/bundle/`; JSON is not parsed automatically. Each connector has a 64 KiB total UTF-8 content limit, with no NULs.

The digest covers exact entry text and all extra names and contents, including line endings, independent of file order or package metadata. For a single file it remains the SHA-256 of the UTF-8 entry.

For managed v2 or v3, submit a shared draft through [administrator MCP](../reference/built-in-tools.md#sdk-connector-authoring) or [deliver selected directories as read-only data](../self-host/operate.md#deliver-installed-sdk-connectors). Validation alone never switches the active revision. After a switch, configuration change or binding replacement, request fresh Ask approval, even for tools without targets. Review all capabilities together: an invalid declaration blocks the entire revision. If prompts or resources need HTTPS, the operator must [approve reads](../self-host/operate.md#approve-sdk-reads) for the new bundle digest.

### Build a wheel

Build only your own reviewed project, independently of Umbod. Verify the archive contains only safe, unique relative paths and regular files before extracting it into a fresh directory outside Python import paths. Do not install the package or resolve connector dependencies:

```bash
artifacts=$(mktemp -d)
uv build --wheel --out-dir "$artifacts"
python -m zipfile -e "$artifacts"/*.whl "$artifacts/data"
(cd "$artifacts" && umbod connectors validate-sources --dist-info "$artifacts"/data/*.dist-info)
```

Run the host command from outside the unpacked tree. Check that the actual wheel's `Requires-Dist` meets the same SDK policy. Compare the project, wheel and any MCP draft directory by directory. For MCP, supply the entry as `source` and the complete extras as `files`, **not** the packaging descriptor. The same bytes must produce the same digest, profile and manifest.

### Package an update

Keep the canonical distribution name, exact source directory and declared connector ID stable. The first two identify the installed connector across versions and path changes; changing the declared ID blocks switching. Use a new key for a new identity. Other keys and shared drafts never inherit settings or grants, even for identical source.

The first successful delivery pins an unpublished revision. A different bundle, even a helper or asset change, becomes a candidate; metadata alone does not. Both delivery routes run verified stored revisions in Monty, never live files. Missing or corrupt stored bytes block use of that revision without falling back to disk. Follow [revision review](sdk-connector-http.md#update-a-published-connector) to switch, including for rollbacks.

## Deliver in a core image

Use a trusted Dockerfile in the fresh artifact directory. Copy only the verified distribution tree, including `.dist-info` and its sibling source directories. Never execute a supplied Dockerfile or package entry point, add files to `PYTHONPATH`, or replace the SDK in the core image.

```dockerfile
FROM scratch AS data
COPY data/ /distribution/
FROM ghcr.io/computerlovetech/umbod:{{ release.imageTag }}
COPY --from=data /distribution/ /opt/umbod-connectors/my-connectors/
```

Build and validate the actual image with its own SDK before pushing it. Use a new immutable tag for each build. Check the metadata directory name against the unpacked wheel.

```bash
export CORE_IMAGE=registry.example.com/your-org/umbod:{{ release.imageTag }}-my-connectors-1
docker build --tag "$CORE_IMAGE" "$artifacts"
docker run --rm "$CORE_IMAGE" umbod connectors validate-sources \
  --dist-info /opt/umbod-connectors/my-connectors/my_connectors-0.1.0.dist-info
docker push "$CORE_IMAGE"
```

For Helm, merge these settings into your release values and [install or upgrade](../self-host/install.md#4-install). Choose a [generation](../self-host/operate.md#deliver-installed-sdk-connectors) higher than any previous selection, including when rolling back.

```yaml
core:
  image:
    repository: registry.example.com/your-org/umbod
    tag: "{{ release.imageTag }}-my-connectors-1"
installedConnectors:
  generation: 1
  packages:
    - name: my-connectors
      dist_info: /opt/umbod-connectors/my-connectors/my_connectors-0.1.0.dist-info
      directories: [my_connector]
```

## Verify access

1. Check both API and MCP startup diagnostics. In **Administration → Connectors**, locate the installed distribution and directory. Use its managed UUID for REST, not the distribution name, directory, source ID or digest.
2. Review the active source, settings and destinations. [Configure the connector](../use/connectors.md#add-an-api), entering credentials only in the authenticated GUI. Publishing, activating capabilities and granting access are separate actions.
3. Assign each intended capability to a registered group using its exact kind and key. For Admin MCP, use the `sdk:<uuid>` returned by `list_connectors`. A connector-wide grant cannot authorize a managed capability.
4. Sign in as a member of that group and verify discovery and invocation. Check that a user without the grant cannot discover or call the capability.
