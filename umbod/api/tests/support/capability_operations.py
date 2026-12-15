def activate(kind: str, key: str, status: str) -> dict[str, str]:
    return {
        "operation": "set_capability_activation",
        "capability_kind": kind,
        "capability_key": key,
        "activation_status": status,
    }


def invocation_policy(key: str, mode: str, revision: int) -> dict[str, str | int]:
    return {
        "operation": "set_capability_invocation_policy",
        "capability_kind": "tool",
        "capability_key": key,
        "mode": mode,
        "expected_revision": revision,
    }
