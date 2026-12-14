from umbod.core.diagnostics import PublishingSignalFailureHandler
from umbod.core.signals import Signal
from umbod.logging import LogSeverity, StructuredLogRecord, create_application_failure_signal, emit_structured_record

from ..config import S3ContentConfig
from .diagnostics import S3Failure
from .edge import ClientProvider, SDKClientProvider
from .observed import ObservedClientProvider


class S3FailureLoggingReceiver:
    def __call__(self, event: S3Failure) -> None:
        emit_structured_record(StructuredLogRecord(
            body="S3 operation failed",
            severity=LogSeverity.ERROR,
            event_name="s3.operation.failed",
            attributes={
                "component": "s3",
                "operation": event.operation,
                "category": event.category,
                "aws.error_code": event.aws_code,
                "status_code": event.status_code,
                "retryable": event.retryable,
                "elapsed_ms": event.elapsed_ms,
                "exception.type": event.exception_type,
                "exception.stacktrace": event.stacktrace,
            },
        ))


def create_s3_provider(config: S3ContentConfig) -> ClientProvider:
    failures = Signal[S3Failure](PublishingSignalFailureHandler(create_application_failure_signal()))
    failures.connect("s3.failure.logging", S3FailureLoggingReceiver())
    return ObservedClientProvider(SDKClientProvider(config), failures)
