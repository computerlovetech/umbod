cluster_registry="${lock_directory}/kind-runtime-clusters/${docker_daemon_id}"
cluster_registration=""

register_cluster() {
    local token
    if [[ ! "${cluster_name}" =~ ^[a-z0-9][a-z0-9.-]*$ ]]; then
        printf 'Invalid Kind cluster name: %s\n' "${cluster_name}" >&2
        return 1
    fi
    token="$(openssl rand -hex 16)"
    mkdir -p "${cluster_registry}"
    mkdir "${cluster_registry}/${token}.${cluster_name}"
    cluster_registration="${cluster_registry}/${token}.${cluster_name}"
    python3 -c '
import json
import sys

mount = {"hostPath": sys.argv[1], "containerPath": "/umbod-runtime-" + sys.argv[2], "readOnly": True}
node = {"role": "control-plane", "extraMounts": [mount]}
json.dump({"kind": "Cluster", "apiVersion": "kind.x-k8s.io/v1alpha4", "nodes": [node]}, sys.stdout)
' "${cluster_registration}" "${token}" > "${host_temporary_directory}/kind.json"
}

owned_nodes() {
    local nodes="$1" token="$2" id mounts destination
    while IFS= read -r id; do
        [[ -n "${id}" ]] || continue
        [[ "${id}" =~ ^[0-9a-f]{64}$ ]] || return 1
        mounts="$(docker container inspect --format '{{range .Mounts}}{{println .Destination}}{{end}}' "${id}")" || return 1
        while IFS= read -r destination; do
            if [[ "${destination}" == "/umbod-runtime-${token}" ]]; then
                printf '%s\n' "${id}"
                break
            fi
        done <<< "${mounts}"
    done <<< "${nodes}"
}

cleanup_registration() {
    local registration="$1" current="$2" entry="${1##*/}" nodes owned id remaining
    local token="${entry%%.*}" name="${entry#*.}"
    [[ "${token}" =~ ^[0-9a-f]{32}$ && "${name}" =~ ^[a-z0-9][a-z0-9.-]*$ ]] || return 1
    local filter="label=io.x-k8s.kind.cluster=${name}"
    nodes="$(docker ps -aq --no-trunc --filter "${filter}")" || return 1
    owned="$(owned_nodes "${nodes}" "${token}")" || return 1
    if [[ "${current}" == true && "${nodes}" == "${owned}" ]]; then
        if [[ -z "${nodes}" ]]; then
            local clusters
            clusters="$(kind get clusters)" || return 1
            if grep -Fxq -- "${name}" <<< "${clusters}"; then
                printf 'Cannot establish ownership of Kind cluster: %s\n' "${name}" >&2
                return 1
            fi
        fi
        kind delete cluster --name "${name}" || return 1
    elif [[ -n "${owned}" ]]; then
        printf 'Cleaning abandoned Kind cluster: %s\n' "${name}" >&2
        while IFS= read -r id; do
            docker container rm -fv "${id}" >/dev/null || return 1
        done <<< "${owned}"
    fi
    remaining="$(docker ps -aq --no-trunc --filter "${filter}")" || return 1
    remaining="$(owned_nodes "${remaining}" "${token}")" || return 1
    [[ -z "${remaining}" ]] || return 1
    rmdir "${registration}"
}

recover_clusters() {
    local registration status=0
    for registration in "${cluster_registry}"/*; do
        [[ -d "${registration}" && ! -L "${registration}" ]] || continue
        if ! cleanup_registration "${registration}" false; then
            printf 'Failed to recover Kind registration: %s\n' "${registration}" >&2
            status=1
        fi
    done
    return "${status}"
}
