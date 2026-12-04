set -euo pipefail

image="${1:?Usage: bash smoke.sh IMAGE [UI_PORT] [MCP_PORT]}"
ui_port="${2:-8000}"
mcp_port="${3:-8011}"
workspace="http://127.0.0.1:${ui_port}"
mcp_origin="http://127.0.0.1:${mcp_port}"
artifacts="$(mktemp -d)"
name="umbod-standalone-smoke-${artifacts##*.}"

cleanup() {
    local status=$?
    if [[ "$status" != 0 ]]; then
        docker logs "$name" >&2 || true
    fi
    docker rm --force "$name" >/dev/null 2>&1 || true
    docker volume rm "$name" >/dev/null 2>&1 || true
    docker network rm "$name" >/dev/null 2>&1 || true
    rm -rf "$artifacts"
}
trap cleanup EXIT

start_umbod() {
    local launch=("$image")
    if [[ "$ui_port" != 8000 || "$mcp_port" != 8011 ]]; then
        launch=(--user 10001:10001 "$image" umbod local serve --container --data-dir /data \
            --ui-port "$ui_port" --mcp-port "$mcp_port")
    fi
    docker run --detach --name "$name" --network "$name" --stop-timeout 30 \
        --publish "127.0.0.1:${ui_port}:${ui_port}" --publish "127.0.0.1:${mcp_port}:${mcp_port}" \
        --volume "${name}:/data" "${launch[@]}" >/dev/null
    for origin in "$workspace" "$mcp_origin"; do
        curl --fail --silent --show-error --retry 30 --retry-delay 1 --retry-all-errors --max-time 2 \
            "${origin}/system/health" > /dev/null 2> "${artifacts}/startup.log" || {
            tail -5 "${artifacts}/startup.log" >&2
            return 1
        }
    done
}

mcp_request() {
    curl --fail --silent --show-error --max-time 10 \
        -H "Authorization: Bearer ${token}" \
        -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
        "$@" "${mcp_origin}/mcp"
}

docker network create --driver bridge --opt com.docker.network.bridge.enable_icc=false \
    --opt com.docker.network.bridge.host_binding_ipv4=127.0.0.1 "$name" >/dev/null
start_umbod
docker exec "$name" python -c 'from pathlib import Path; assert Path("/proc/1").stat().st_uid == 10001'
curl -fsS "${workspace}/" > "${artifacts}/index.html"
curl -fsS "${workspace}/app-config.json" > "${artifacts}/config.json"
curl -fsS "${workspace}/api/me/profile" > "${artifacts}/profile.json"
python3 - "$artifacts" "$mcp_origin" <<'PY'
import json
from pathlib import Path
import sys

artifacts = Path(sys.argv[1])
assert "_app/immutable/" in (artifacts / "index.html").read_text()
config = json.loads((artifacts / "config.json").read_text())
assert (config["mode"], config["apiBaseUrl"], config["mcpBaseUrl"]) == ("local", "/api", sys.argv[2])
assert json.loads((artifacts / "profile.json").read_text())["user"]["email"] == "local@umbod.invalid"
PY

for origin in "$workspace" "$mcp_origin"; do
    [[ "$(curl -sS -o /dev/null -w '%{http_code}' -H 'Host: unexpected.invalid' "${origin}/system/health")" == 400 ]]
done
write_group=(-H 'Content-Type: application/json' --data '{"group_id":"standalone-smoke"}')
[[ "$(curl -sS -o /dev/null -w '%{http_code}' -H 'Origin: https://unexpected.invalid' \
    "${write_group[@]}" "${workspace}/api/admin/groups")" == 403 ]]
[[ "$(curl -sS -o /dev/null -w '%{http_code}' -H "Origin: ${workspace}" \
    "${write_group[@]}" "${workspace}/api/admin/groups")" == 204 ]]

docker run --rm --network "$name" --entrypoint python "$image" -c '
import socket
import sys

address = socket.gethostbyname(sys.argv[1])
for port in map(int, sys.argv[2:]):
    try:
        connection = socket.create_connection((address, port), timeout=1)
    except (TimeoutError, ConnectionRefusedError):
        continue
    with connection:
        raise SystemExit(f"A bridge peer reached the direct container port {port}")
' "$name" "$ui_port" "$mcp_port"

token="$(docker exec "$name" python -c 'from umbod.config import defaults; print(defaults.MCP_TEST_BEARER_TOKEN)')"
mcp_request -D "${artifacts}/mcp-headers" --data \
    '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"standalone-smoke","version":"1"}}}' \
    > "${artifacts}/mcp-initialize"
session="$(awk 'tolower($1)=="mcp-session-id:" {sub(/\r$/, "", $2); print $2}' "${artifacts}/mcp-headers")"
[[ -n "$session" ]]
mcp_headers=(-H "Mcp-Session-Id: ${session}" -H 'MCP-Protocol-Version: 2025-03-26')
mcp_request "${mcp_headers[@]}" --data '{"jsonrpc":"2.0","method":"notifications/initialized"}'
mcp_request "${mcp_headers[@]}" --data '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' \
    > "${artifacts}/mcp-tools"
grep -q '"name":"admin_discover"' "${artifacts}/mcp-tools"

docker stop "$name" >/dev/null
[[ "$(docker inspect --format '{{.State.ExitCode}}' "$name")" == 0 ]]
docker rm "$name" >/dev/null
start_umbod
curl -fsS "${workspace}/api/admin/groups" > "${artifacts}/groups.json"
python3 -c 'import json, sys; assert any(group["group_id"] == "standalone-smoke" for group in json.load(sys.stdin)["groups"])' \
    < "${artifacts}/groups.json"
printf '%s\n' 'Standalone image passed workspace, request guards, direct bridge isolation, MCP, and volume persistence checks.'
