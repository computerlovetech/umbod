class InvalidSettingsOperation(ValueError):
    def __init__(self) -> None:
        super().__init__("Invalid settings operation")


class SettingsRevisionConflict(RuntimeError):
    def __init__(self) -> None:
        super().__init__("Settings revision conflict")


class SettingsPermissionDenied(PermissionError):
    def __init__(self) -> None:
        super().__init__("System settings require an administrator")


class SettingsStorageUnavailable(RuntimeError):
    def __init__(self) -> None:
        super().__init__("System settings storage is unavailable")
