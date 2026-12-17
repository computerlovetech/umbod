import aiosqlite

MAX_ATTEMPTS = 5

_SCHEMA = {
    "analytics_projection_queue": """
        CREATE INDEX analytics_projection_queue ON analytics_raw_batches(received_at_us, id)
        WHERE projection_state IN ('pending', 'processing')
    """,
    "analytics_projection_leases": f"""
        CREATE TABLE analytics_projection_leases (
            receipt_id INTEGER PRIMARY KEY REFERENCES analytics_raw_batches(id) ON DELETE CASCADE,
            attempt INTEGER NOT NULL CHECK(attempt BETWEEN 1 AND {MAX_ATTEMPTS}),
            token TEXT,
            available_at_us INTEGER NOT NULL
        )
    """,
    "analytics_activity_facts": """
        CREATE TABLE analytics_activity_facts (
            activity_id TEXT PRIMARY KEY NOT NULL,
            activity_json TEXT NOT NULL CHECK(json_valid(activity_json))
        )
    """,
    "analytics_projection_evidence": """
        CREATE TABLE analytics_projection_evidence (
            receipt_id INTEGER NOT NULL,
            position INTEGER NOT NULL CHECK(position >= 0),
            resource_index INTEGER NOT NULL,
            scope_index INTEGER NOT NULL,
            record_index INTEGER NOT NULL,
            point_index INTEGER NOT NULL,
            signal TEXT NOT NULL CHECK(signal IN ('logs', 'metrics', 'traces')),
            owner_id TEXT,
            received_at_us INTEGER NOT NULL,
            activity_id TEXT REFERENCES analytics_activity_facts(activity_id),
            evidence_json TEXT CHECK(evidence_json IS NULL OR json_valid(evidence_json)),
            disposition TEXT CHECK(disposition IN ('unmapped', 'non_activity', 'failed')),
            PRIMARY KEY(receipt_id, position),
            CHECK((activity_id IS NULL) = (evidence_json IS NULL)),
            CHECK((activity_id IS NULL) <> (disposition IS NULL))
        )
    """,
}


_METRICS = {
    "analytics_metric_points": """
CREATE TABLE analytics_metric_points (
    receipt_id INTEGER NOT NULL,
    position INTEGER NOT NULL CHECK(position >= 0),
    resource_index INTEGER NOT NULL,
    scope_index INTEGER NOT NULL,
    record_index INTEGER NOT NULL,
    point_index INTEGER NOT NULL,
    owner_id TEXT,
    received_at_us INTEGER NOT NULL,
    stream_id TEXT NOT NULL,
    point_json TEXT NOT NULL CHECK(json_valid(point_json)),
    PRIMARY KEY(receipt_id, position)
)
    """,
    "analytics_metric_stream": "CREATE INDEX analytics_metric_stream ON analytics_metric_points(owner_id, stream_id, received_at_us)",
}


async def migrate_metric_schema(connection: aiosqlite.Connection) -> None:
    for statement in _METRICS.values():
        await connection.execute(statement.strip())


async def migrate_projection_schema(connection: aiosqlite.Connection) -> None:
    for statement in _SCHEMA.values():
        await connection.execute(statement.strip())


async def validate_projection_schema(connection: aiosqlite.Connection) -> None:
    for name, statement in (_SCHEMA | _METRICS).items():
        async with connection.execute(
            "SELECT sql FROM sqlite_schema WHERE name = ? AND type IN ('table', 'index')",
            (name,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None or row[0].split() != statement.split():
            raise ValueError("Invalid analytics projection schema")
