from __future__ import annotations


class ConfigurationCheckResult:
    def __init__(self, *, valid: bool, **details: object) -> None:
        if set(details) - {"message", "field_messages"}:
            raise TypeError("Unexpected configuration check result fields")
        self.valid = valid
        self.message = details.get("message")
        self.field_messages = details.get("field_messages", {})

    def valid() -> ConfigurationCheckResult:
        return ConfigurationCheckResult(valid=True)

    def invalid(*args: str, **details: object) -> ConfigurationCheckResult:
        if len(args) > 1:
            raise TypeError("invalid() accepts at most one positional message argument")
        if args:
            details["message"] = args[0]
        return ConfigurationCheckResult(valid=False, **details)


def _export_configuration_check_result(result: object) -> dict[str, object] | None:
    if type(result) is bool:
        return {"valid": result, "message": None if result else "Configuration check failed.", "field_messages": {}}
    if type(result) is ConfigurationCheckResult:
        return {"valid": result.valid, "message": result.message, "field_messages": result.field_messages}
    return None
