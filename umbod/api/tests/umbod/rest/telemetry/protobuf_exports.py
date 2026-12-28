from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest


def tool_called_export() -> ExportLogsServiceRequest:
    request = ExportLogsServiceRequest()
    resource = request.resource_logs.add()
    resource.resource.attributes.add(
        key="service.name"
    ).value.string_value = "coding-agent"
    record = resource.scope_logs.add().log_records.add(
        severity_text="INFO", event_name="tool.called"
    )
    record.body.string_value = "private telemetry payload"
    record.attributes.add(key="session.id").value.string_value = "session-1"
    record.attributes.add(key="tool.name").value.string_value = "read-file"
    return request
