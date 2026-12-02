import re
import subprocess
import sys


ENVIRONMENT_KEY = "UMBOD_MCP_REQUIRE_PUBLIC_IP"
SETTING = "config.mcp.requirePublicIp"


def render(chart: str, *overrides: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["helm", "template", "umbod", chart, "--show-only", "templates/core-deployment.yaml", *overrides],
        capture_output=True,
        text=True,
        check=False,
    )


def validate_shared_environment(chart: str, expected: str, *overrides: str) -> None:
    result = render(chart, *overrides)
    result.check_returncode()
    api, mcp = result.stdout.split("        - name: mcp\n")
    for component, container in (("API", api), ("MCP", mcp)):
        entries = re.findall(rf"^            - name: {ENVIRONMENT_KEY}\n(.*)$", container, re.MULTILINE)
        if entries != [f'              value: "{expected}"']:
            raise SystemExit(f"{component} must receive exactly one quoted {ENVIRONMENT_KEY}={expected}: {entries}")


def validate_rejected_override(chart: str, option: str, setting: str, diagnostic: str) -> None:
    result = render(chart, option, setting)
    if result.returncode == 0 or diagnostic not in result.stderr:
        raise SystemExit(f"Expected schema rejection for {setting}: {result.stderr}")


def main() -> None:
    chart = sys.argv[1]
    validate_shared_environment(chart, "false")
    validate_shared_environment(chart, "true", "--set", f"{SETTING}=true")
    validate_rejected_override(chart, "--set-string", f"{SETTING}=false", "requirePublicIp")
    validate_rejected_override(chart, "--set", f"{SETTING}=null", "requirePublicIp")
    for component in ("api", "mcp"):
        validate_rejected_override(chart, "--set", f"core.{component}.env.{ENVIRONMENT_KEY}=false", ENVIRONMENT_KEY)


if __name__ == "__main__":
    main()
