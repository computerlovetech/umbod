from umbod.core.access_logging import AccessLogRecord


class MemoryAccessLogSink:
    def __init__(self) -> None:
        self.records: list[AccessLogRecord] = []

    def write(self, record: AccessLogRecord) -> None:
        self.records.append(record)
