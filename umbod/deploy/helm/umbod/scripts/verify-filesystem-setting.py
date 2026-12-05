import json
import os
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen


FILE_API_PATHS = ("/api/me/filesystem/namespaces", "/api/admin/filesystem/namespaces")
LIMIT_ENVIRONMENT_KEYS = ("UMBOD_FILESYSTEM_UPLOAD_MAX_BYTES", "UMBOD_FILESYSTEM_PREVIEW_MAX_BYTES")


def status(url: str) -> int:
    headers = {"Authorization": "Bearer " + os.environ["UMBOD_MCP_TEST_BEARER_TOKEN"]}
    try:
        with urlopen(Request(url, headers=headers), timeout=10) as response:
            return response.status
    except HTTPError as error:
        return error.code


def main() -> None:
    api_base, frontend_base, expected = sys.argv[1:]
    assert expected in ("enabled", "disabled"), expected
    enabled = expected == "enabled"
    assert os.environ["UMBOD_FILESYSTEM_ENABLED"] == ("true" if enabled else "false")
    for key in LIMIT_ENVIRONMENT_KEYS:
        assert (key in os.environ) == enabled, key
    assert status(api_base + "/system/health") == 200
    for path in FILE_API_PATHS:
        observed = status(api_base + path)
        # Off must be a plain 404; on may answer or refuse the caller, but must not be absent or failing.
        assert (observed != 404 and observed < 500) if enabled else observed == 404, (path, observed)
    with urlopen(frontend_base + "/app-config.json", timeout=10) as response:
        public_configuration = json.loads(response.read())
    # The frontend omits the key while the filesystem is on; a missing key means enabled.
    assert public_configuration.get("filesystemEnabled", True) is enabled, public_configuration


if __name__ == "__main__":
    main()
