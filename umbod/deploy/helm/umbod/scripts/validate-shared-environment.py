import re
import subprocess
import sys


PUBLIC_IP = "UMBOD_MCP_REQUIRE_PUBLIC_IP"
TOOL_MODE = "UMBOD_TOOL_EXPOSURE_DEFAULT_MODE"


def render(chart: str, *overrides: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["helm", "template", "umbod", chart, "--show-only", "templates/core-deployment.yaml", *overrides],
        capture_output=True,
        text=True,
        check=False,
    )


def validate_shared_environment(chart: str, key: str, expected: str, *overrides: str) -> None:
    result = render(chart, *overrides)
    result.check_returncode()
    api, mcp = result.stdout.split("        - name: mcp\n")
    for component, container in (("API", api), ("MCP", mcp)):
        entries = re.findall(rf"^            - name: {key}\n(.*)$", container, re.MULTILINE)
        if entries != [f'              value: "{expected}"']:
            raise SystemExit(f"{component} must receive exactly one quoted {key}={expected}: {entries}")


def validate_rejected_override(chart: str, option: str, setting: str, diagnostic: str) -> None:
    result = render(chart, option, setting)
    if result.returncode == 0 or diagnostic not in result.stderr:
        raise SystemExit(f"Expected schema rejection for {setting}: {result.stderr}")


def main() -> None:
    chart = sys.argv[1]
    policy = "config.mcp.requirePublicIp"
    validate_shared_environment(chart, PUBLIC_IP, "false")
    validate_shared_environment(chart, PUBLIC_IP, "true", "--set", f"{policy}=true")
    validate_rejected_override(chart, "--set-string", f"{policy}=false", "requirePublicIp")
    validate_rejected_override(chart, "--set", f"{policy}=null", "requirePublicIp")

    mode = "config.toolExposure.defaultMode"
    validate_shared_environment(chart, TOOL_MODE, "direct")
    for value in ("direct", "deferred", "code_mode"):
        validate_shared_environment(chart, TOOL_MODE, value, "--set", f"{mode}={value}")
    for value in ("", "code-mode", "DIRECT", "unknown", "true", "null"):
        validate_rejected_override(chart, "--set", f"{mode}={value}", "defaultMode")
    validate_rejected_override(chart, "--set", "config.toolExposure=null", "toolExposure")

    for component in ("api", "mcp"):
        for key, value in ((PUBLIC_IP, "false"), (TOOL_MODE, "deferred")):
            validate_rejected_override(chart, "--set", f"core.{component}.env.{key}={value}", key)


if __name__ == "__main__":
    main()
