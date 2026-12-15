import hashlib
import ipaddress
import json
from collections.abc import Mapping
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

Harness = Literal["codex", "claude-code"]
PLUGIN_VERSION = "0.1.1"


def normalize_endpoint(value: str) -> str:
    if not value or any(character.isspace() or ord(character) < 32 for character in value):
        raise ValueError("The MCP endpoint must be an absolute URL without whitespace")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        _ = parsed.port
    except ValueError as error:
        raise ValueError("The MCP endpoint has an invalid host or port") from error
    if parsed.scheme not in {"http", "https"} or not host:
        raise ValueError("The MCP endpoint must use HTTP or HTTPS with a host")
    if parsed.username is not None or parsed.password is not None or "?" in value or "#" in value:
        raise ValueError("The MCP endpoint must not contain credentials, a query, or a fragment")
    if any(character in value for character in ('\\', '$', '{', '}')):
        raise ValueError("The MCP endpoint must be a literal URL without placeholders or backslashes")
    if parsed.scheme == "http" and not is_loopback(host):
        raise ValueError("Non-loopback MCP endpoints must use HTTPS")
    path = parsed.path.rstrip("/")
    if not path.endswith("/mcp"):
        path += "/mcp"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def marketplace_name(endpoint: str) -> str:
    identity = hashlib.sha256(normalize_endpoint(endpoint).encode("utf-8")).hexdigest()[:12]
    return f"umbod-{identity}"


def render_package(
    endpoint: str,
    license_text: str,
    harness: Harness,
    run_diagnostics_skill: str,
    create_portable_connector_skill: str,
) -> Mapping[str, str]:
    if harness not in {"codex", "claude-code"}:
        raise ValueError("Unsupported harness")
    selected_endpoint = normalize_endpoint(endpoint)
    marketplace = {
        "name": marketplace_name(selected_endpoint),
        "interface": {"displayName": "Umbod"},
        "plugins": [
            {
                "name": "umbod",
                "source": {"source": "local", "path": "./plugins/umbod"},
                "policy": {"installation": "AVAILABLE", "authentication": "ON_USE"},
                "category": "Productivity",
            }
        ],
    }
    marketplace_path = ".agents/plugins/marketplace.json"
    manifest_directory = ".codex-plugin"
    if harness == "claude-code":
        marketplace = {
            "name": marketplace_name(selected_endpoint),
            "owner": {"name": "Computerlove", "url": "https://computerlove.tech"},
            "plugins": [{"name": "umbod", "source": "./plugins/umbod"}],
        }
        marketplace_path = ".claude-plugin/marketplace.json"
        manifest_directory = ".claude-plugin"
    plugin = _plugin_entries(selected_endpoint, manifest_directory, license_text, run_diagnostics_skill, create_portable_connector_skill)
    return {
        marketplace_path: json.dumps(marketplace, indent=2) + "\n",
        **{f"plugins/umbod/{path}": content for path, content in plugin.items()},
    }


def render_claude_browser_plugin(
    endpoint: str,
    license_text: str,
    run_diagnostics_skill: str,
    create_portable_connector_skill: str,
) -> Mapping[str, str]:
    return _plugin_entries(normalize_endpoint(endpoint), ".claude-plugin", license_text, run_diagnostics_skill, create_portable_connector_skill)


def _plugin_entries(
    endpoint: str,
    manifest_directory: str,
    license_text: str,
    run_diagnostics_skill: str,
    create_portable_connector_skill: str,
) -> Mapping[str, str]:
    if not all(content.strip() for content in (license_text, run_diagnostics_skill, create_portable_connector_skill)):
        raise ValueError("The canonical skills and license must not be empty")
    manifest = {
        "name": "umbod",
        "version": PLUGIN_VERSION,
        "description": "Discover and use the connected apps available to your Umbod account.",
        "author": {"name": "Computerlove", "url": "https://computerlove.tech"},
        "homepage": "https://umbod.ai",
        "repository": "https://github.com/computerlovetech/umbod",
        "license": "MIT",
        "skills": "./skills/",
        "mcpServers": "./.mcp.json",
    }
    mcp = {"mcpServers": {"umbod": {"type": "http", "url": endpoint}}}
    return {
        f"{manifest_directory}/plugin.json": json.dumps(manifest, indent=2) + "\n",
        ".mcp.json": json.dumps(mcp, indent=2) + "\n",
        "skills/run-diagnostics/SKILL.md": run_diagnostics_skill,
        "skills/create-portable-connector/SKILL.md": create_portable_connector_skill,
        "LICENSE": license_text,
    }
