from umbod.core.connectors.portable import PortableFailureCode, PortableToolFailure
from umbod.core.responses import ToolErrorDetails


_MESSAGES = {
    PortableFailureCode.INVALID_INPUT: "The service rejected the input. Check the supplied values.",
    PortableFailureCode.NOT_FOUND: "The requested resource is unavailable. Check the reference and access.",
    PortableFailureCode.CONFLICT: "The operation conflicts with the current state. Review the latest data.",
    PortableFailureCode.DEPENDENCY_UNAVAILABLE: "A required service is unavailable. Check its availability.",
    PortableFailureCode.RATE_LIMITED: "The service has limited requests. Check its rate limit and wait for capacity.",
    PortableFailureCode.PERMISSION_DENIED: "The service denied access. Ask an administrator to check the connector's permissions.",
    PortableFailureCode.BUSINESS_RULE_REJECTED: "The service rejected the operation. Check the business prerequisites.",
}


def portable_failure_details(failure: PortableToolFailure) -> ToolErrorDetails:
    return ToolErrorDetails(code=f"portable_{failure.code.value}", message=_MESSAGES[failure.code], issues=())
