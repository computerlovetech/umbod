from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import blake2b

from psycopg import sql

from umbod.core.persistence.query import (
    AllFields,
    AllOf,
    AnyOf,
    ColumnType,
    DeleteQuery,
    Equals,
    Field,
    GeneratedIntegerKeyInsertCommand,
    GreaterThan,
    InsertCommand,
    KeyT,
    LessThan,
    NoFilter,
    Not,
    OneOf,
    OrderBy,
    Predicate,
    Query,
    ResultT,
    RowT,
    Table,
    UpsertCommand,
    _encode_model,
    _portable_integer,
    validate_query,
)
from umbod.infrastructure.persistence.postgresql.value_mapping import (
    PostgreSQLValueMapper,
)


_COLUMN_DEFINITIONS = {
    ColumnType.TEXT: sql.SQL('TEXT COLLATE pg_catalog."C" NOT NULL'),
    ColumnType.NULLABLE_TEXT: sql.SQL('TEXT COLLATE pg_catalog."C"'),
    ColumnType.INTEGER: sql.SQL("BIGINT NOT NULL"),
    ColumnType.BOOLEAN: sql.SQL("BOOLEAN NOT NULL"),
    ColumnType.JSON: sql.SQL('TEXT COLLATE pg_catalog."C" NOT NULL'),
}
_SYSTEM_COLUMNS = frozenset({"tableoid", "xmin", "cmin", "xmax", "cmax", "ctid"})
_INTERNAL_RELATION_PREFIX = "__umbod_"


def _validate_identifier(name: str) -> None:
    if not name or "\x00" in name or "%" in name or len(name.encode("utf-8")) > 63:
        raise ValueError(f"Invalid PostgreSQL persistence identifier: {name!r}")


def identifier(name: str) -> sql.Identifier:
    _validate_identifier(name)
    return sql.Identifier(name)


def _validate_table(table: Table[RowT, KeyT]) -> None:
    _validate_identifier(table.name)
    if table.name.startswith(_INTERNAL_RELATION_PREFIX):
        raise ValueError(f"PostgreSQL table name {table.name!r} is reserved")
    for field in table.row_codec.fields:
        _validate_identifier(field.name)
        if field.name in _SYSTEM_COLUMNS:
            raise ValueError(f"Invalid PostgreSQL persistence column: {field.name!r}")
    if len({field.name for field in table.key_codec.fields}) != len(
        table.key_codec.fields
    ):
        raise ValueError(f"Table {table.name} requires unique key fields")


def _key_columns(table: Table[RowT, KeyT]) -> sql.Composed:
    return sql.SQL(", ").join(
        identifier(field.name) for field in table.key_codec.fields
    )


def _conflict_target(table: Table[RowT, KeyT]) -> sql.Composed:
    return sql.SQL(" ON CONFLICT ({}) ").format(_key_columns(table))


def _order_field(field: Field[RowT, object]) -> sql.Composable:
    column = identifier(field.name)
    if field.codec.column_type is ColumnType.NULLABLE_TEXT:
        return column + sql.SQL(" NULLS FIRST")
    return column


def _comparison(
    predicate: Equals[RowT, object]
    | GreaterThan[RowT, object]
    | LessThan[RowT, object],
    mapper: PostgreSQLValueMapper,
) -> tuple[sql.Composable, tuple[object, ...]]:
    operator = {
        Equals: sql.SQL("="),
        GreaterThan: sql.SQL(">"),
        LessThan: sql.SQL("<"),
    }[type(predicate)]
    value = predicate.field.codec.encode(predicate.value)
    return (
        sql.SQL("({} {} {})").format(
            identifier(predicate.field.name), operator, sql.Placeholder()
        ),
        (mapper.bind(predicate.field.codec.column_type, value),),
    )


@dataclass(frozen=True, slots=True)
class CompiledStatement:
    statement: sql.Composable
    parameters: tuple[object, ...]


class PostgreSQLCompiler:
    def __init__(self, schema: str) -> None:
        _validate_identifier(schema)
        self._schema = schema
        self._mapper = PostgreSQLValueMapper()

    def table_identifier(self, name: str) -> sql.Identifier:
        _validate_identifier(name)
        return sql.Identifier(self._schema, name)

    def select(
        self, table: Table[RowT, KeyT], query: Query[RowT, ResultT], *, limit_one: bool
    ) -> CompiledStatement:
        _validate_table(table)
        validate_query(table, query)
        fields = (
            table.row_codec.fields
            if isinstance(query.projection, AllFields)
            else query.projection.fields
        )
        predicate, parameters = self._predicate(query.filter)
        statement = sql.SQL("SELECT {} FROM {} WHERE {}").format(
            sql.SQL(", ").join(identifier(field.name) for field in fields),
            self.table_identifier(table.name),
            predicate,
        )
        if isinstance(query.ordering, OrderBy):
            statement += sql.SQL(" ORDER BY {}").format(
                sql.SQL(", ").join(
                    _order_field(field) for field in query.ordering.fields
                )
            )
        limit = query.limit
        if limit_one:
            limit = 1 if limit is None else min(limit, 1)
        if limit is not None:
            statement += sql.SQL(" LIMIT {}").format(sql.Literal(min(limit, 2**63 - 1)))
        return CompiledStatement(statement, parameters)

    def insert(
        self, table: Table[RowT, KeyT], command: InsertCommand[RowT]
    ) -> CompiledStatement:
        _validate_table(table)
        values = _encode_model(table, command.row, table.row_codec.fields)
        compiled = self._insert_values(table, values)
        return CompiledStatement(
            compiled.statement + _conflict_target(table) + sql.SQL("DO NOTHING"),
            compiled.parameters,
        )

    def generated_insert(
        self,
        table: Table[RowT, KeyT],
        command: GeneratedIntegerKeyInsertCommand[RowT],
        *,
        generated_key: int,
    ) -> CompiledStatement:
        _validate_table(table)
        if command.generated_field not in table.key_codec.fields:
            raise ValueError("Generated field must belong to the table key")
        if command.generated_field.codec.column_type is not ColumnType.INTEGER:
            raise ValueError("Generated field must be an integer key field")
        values = _encode_model(table, command.row, table.row_codec.fields)
        values[command.generated_field.name] = _portable_integer(generated_key)
        return self._insert_values(table, values)

    def upsert(
        self, table: Table[RowT, KeyT], command: UpsertCommand[RowT, KeyT]
    ) -> CompiledStatement:
        _validate_table(table)
        keys = _encode_model(table, command.key, table.key_codec.fields)
        values = _encode_model(table, command.row, table.row_codec.fields)
        for name, value in keys.items():
            if values[name] != value:
                raise ValueError(
                    f"Upsert key does not match row field {table.name}.{name}"
                )
        compiled = self._insert_values(table, values)
        updates = tuple(
            sql.SQL("{0} = excluded.{0}").format(identifier(name))
            for name in values
            if name not in keys
        )
        action = (
            sql.SQL("DO UPDATE SET {}").format(sql.SQL(", ").join(updates))
            if updates
            else sql.SQL("DO NOTHING")
        )
        return CompiledStatement(
            compiled.statement + _conflict_target(table) + action,
            compiled.parameters,
        )

    def delete(
        self, table: Table[RowT, KeyT], query: DeleteQuery[RowT]
    ) -> CompiledStatement:
        _validate_table(table)
        validate_query(table, query)
        predicate, parameters = self._predicate(query.filter)
        return CompiledStatement(
            sql.SQL("DELETE FROM {} WHERE {}").format(
                self.table_identifier(table.name), predicate
            ),
            parameters,
        )

    def create_table(self, table: Table[RowT, KeyT]) -> CompiledStatement:
        _validate_table(table)
        columns = tuple(
            sql.SQL("{} {}").format(
                identifier(field.name), _COLUMN_DEFINITIONS[field.codec.column_type]
            )
            for field in table.row_codec.fields
        )
        key_id = blake2b(table.name.encode(), digest_size=16).hexdigest()
        key = sql.SQL("CONSTRAINT {} PRIMARY KEY ({})").format(
            identifier(f"{_INTERNAL_RELATION_PREFIX}pk_{key_id}"), _key_columns(table)
        )
        return CompiledStatement(
            sql.SQL("CREATE TABLE {} ({})").format(
                self.table_identifier(table.name), sql.SQL(", ").join((*columns, key))
            ),
            (),
        )

    def _insert_values(
        self, table: Table[RowT, KeyT], values: Mapping[str, object]
    ) -> CompiledStatement:
        fields = table.row_codec.fields
        return CompiledStatement(
            sql.SQL("INSERT INTO {} AS target ({}) VALUES ({})").format(
                self.table_identifier(table.name),
                sql.SQL(", ").join(identifier(field.name) for field in fields),
                sql.SQL(", ").join(sql.Placeholder() for _ in fields),
            ),
            tuple(
                self._bind_row_value(table, field, values[field.name])
                for field in fields
            ),
        )

    def _bind_row_value(
        self, table: Table[RowT, KeyT], field: Field[RowT, object], value: object
    ) -> object:
        try:
            return self._mapper.bind(field.codec.column_type, value)
        except (TypeError, ValueError) as error:
            raise TypeError(
                f"Invalid value for {table.name}.{field.name}: {error}"
            ) from error

    def _predicate(
        self, predicate: Predicate[RowT]
    ) -> tuple[sql.Composable, tuple[object, ...]]:
        if isinstance(predicate, NoFilter):
            return sql.SQL("TRUE"), ()
        if isinstance(predicate, (Equals, GreaterThan, LessThan)):
            return _comparison(predicate, self._mapper)
        if isinstance(predicate, OneOf):
            if not predicate.values:
                return sql.SQL("FALSE"), ()
            values = tuple(
                self._mapper.bind(
                    predicate.field.codec.column_type,
                    predicate.field.codec.encode(value),
                )
                for value in predicate.values
            )
            return (
                sql.SQL("({} IN ({}))").format(
                    identifier(predicate.field.name),
                    sql.SQL(", ").join(sql.Placeholder() for _ in values),
                ),
                values,
            )
        if isinstance(predicate, Not):
            statement, values = self._predicate(predicate.predicate)
            return sql.SQL("(NOT {})").format(statement), values
        if isinstance(predicate, (AllOf, AnyOf)):
            return self._compound_predicate(predicate)
        raise TypeError(f"Unsupported typed predicate: {type(predicate).__name__}")

    def _compound_predicate(
        self, predicate: AllOf[RowT] | AnyOf[RowT]
    ) -> tuple[sql.Composable, tuple[object, ...]]:
        is_conjunction = isinstance(predicate, AllOf)
        if not predicate.predicates:
            return (sql.SQL("TRUE") if is_conjunction else sql.SQL("FALSE")), ()
        operator = sql.SQL(" AND ") if is_conjunction else sql.SQL(" OR ")
        compiled = tuple(self._predicate(item) for item in predicate.predicates)
        return (
            sql.SQL("({})").format(
                operator.join(statement for statement, _ in compiled)
            ),
            tuple(value for _, values in compiled for value in values),
        )
