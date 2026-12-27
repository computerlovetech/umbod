from dataclasses import dataclass


@dataclass(frozen=True)
class ConnectorToolRef:
    connector_id: str
    operation_name: str
