import json

from umbod.core.persistence.query import ColumnType, _portable_integer


class PostgreSQLValueMapper:
    def bind(self, column_type: ColumnType, value: object) -> object:
        if column_type is ColumnType.NULLABLE_TEXT and value is None:
            return None
        if column_type in (ColumnType.TEXT, ColumnType.NULLABLE_TEXT):
            if not isinstance(value, str):
                expected = (
                    "str or None" if column_type is ColumnType.NULLABLE_TEXT else "str"
                )
                raise TypeError(f"expected {expected}")
            if "\x00" in value:
                raise TypeError("PostgreSQL text cannot contain NUL")
            return value
        if column_type is ColumnType.INTEGER:
            return _portable_integer(value)
        if column_type is ColumnType.BOOLEAN:
            if not isinstance(value, bool):
                raise TypeError("expected bool")
            return value
        if column_type is ColumnType.JSON:
            return json.dumps(
                value, sort_keys=True, separators=(",", ":"), allow_nan=False
            )
        raise TypeError(f"Unsupported PostgreSQL column type: {column_type}")

    def unbind(self, column_type: ColumnType, value: object) -> object:
        if column_type is ColumnType.JSON:
            if not isinstance(value, str):
                raise TypeError("expected stored JSON text")
            return json.loads(value)
        return self.bind(column_type, value)
