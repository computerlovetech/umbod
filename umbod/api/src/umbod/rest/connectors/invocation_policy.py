from fastapi.responses import JSONResponse

from umbod.core.invocation import ConnectorInvocationPolicyRevisionConflict


def invocation_policy_conflict_response(
    result: ConnectorInvocationPolicyRevisionConflict,
) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={
            "code": "invocation_policy_revision_conflict",
            "conflicts": [
                {
                    "tool_id": conflict.key.operation_name,
                    "expected_revision": conflict.expected_revision,
                    "current_mode": conflict.current_mode,
                    "current_revision": conflict.current_revision,
                }
                for conflict in result.conflicts
            ],
        },
    )
