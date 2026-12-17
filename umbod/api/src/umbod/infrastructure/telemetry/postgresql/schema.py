from psycopg import AsyncConnection
from psycopg.rows import DictRow

from umbod.core.telemetry.analytics import TelemetryAnalyticsUnavailable


_BASELINE = """
CREATE TABLE analytics_schema (version integer PRIMARY KEY);
CREATE TABLE analytics_raw_batches (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    raw_payload bytea NOT NULL,
    encoding text NOT NULL CHECK (encoding IN ('json','protobuf')),
    received_at_us bigint NOT NULL,
    owner_id text COLLATE "C",
    signal text NOT NULL CHECK (signal IN ('logs','metrics','traces')),
    payload_sha256 text NOT NULL,
    projection_state text NOT NULL DEFAULT 'pending'
        CHECK (projection_state IN ('pending','processing','completed','failed'))
);
CREATE INDEX analytics_raw_retention ON analytics_raw_batches(received_at_us, id);
CREATE INDEX analytics_projection_queue ON analytics_raw_batches(received_at_us, id)
    WHERE projection_state IN ('pending','processing');
CREATE TABLE analytics_logs (
    occurred_at_us bigint NOT NULL,
    owner_id text COLLATE "C",
    source text COLLATE "C",
    event_name text COLLATE "C",
    severity text COLLATE "C",
    session_id text COLLATE "C",
    tool_name text COLLATE "C",
    activity_kind text COLLATE "C",
    outcome text COLLATE "C",
    normalization_json text,
    raw_batch_id bigint,
    raw_record_index integer,
    UNIQUE (raw_batch_id, raw_record_index)
);
CREATE INDEX analytics_logs_time_owner ON analytics_logs(occurred_at_us, owner_id);
CREATE INDEX analytics_logs_owner_time ON analytics_logs(owner_id, occurred_at_us);
CREATE TABLE analytics_projection_leases (
    receipt_id bigint PRIMARY KEY REFERENCES analytics_raw_batches(id) ON DELETE CASCADE,
    attempt integer NOT NULL CHECK (attempt BETWEEN 1 AND 5),
    token text,
    available_at_us bigint NOT NULL
);
CREATE TABLE analytics_activity_facts (
    activity_id text PRIMARY KEY,
    activity_json text NOT NULL
);
CREATE TABLE analytics_projection_evidence (
    receipt_id bigint NOT NULL,
    position integer NOT NULL CHECK (position >= 0),
    resource_index integer NOT NULL,
    scope_index integer NOT NULL,
    record_index integer NOT NULL,
    point_index integer NOT NULL,
    signal text NOT NULL CHECK (signal IN ('logs','metrics','traces')),
    owner_id text COLLATE "C",
    received_at_us bigint NOT NULL,
    activity_id text REFERENCES analytics_activity_facts(activity_id),
    evidence_json text,
    disposition text CHECK (disposition IN ('unmapped','non_activity','failed')),
    PRIMARY KEY (receipt_id, position),
    CHECK ((activity_id IS NULL) = (evidence_json IS NULL)),
    CHECK ((activity_id IS NULL) <> (disposition IS NULL))
);
CREATE INDEX analytics_evidence_activity ON analytics_projection_evidence(activity_id) WHERE activity_id IS NOT NULL;
CREATE INDEX analytics_evidence_owner_time ON analytics_projection_evidence(owner_id, received_at_us);
INSERT INTO analytics_schema VALUES (1)
"""


async def ensure_schema(connection: AsyncConnection[DictRow]) -> None:
    await connection.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || ':umbod.analytics', 0))"
    )
    cursor = await connection.execute("SELECT to_regclass('analytics_schema') IS NULL AS missing")
    if (await cursor.fetchone())["missing"]:
        await connection.execute(_BASELINE)
    cursor = await connection.execute("SELECT version FROM analytics_schema")
    if await cursor.fetchall() == [{"version": 1}]:
        await connection.execute("""
CREATE TABLE analytics_metric_points (
    receipt_id BIGINT NOT NULL,
    position INTEGER NOT NULL CHECK(position >= 0),
    resource_index INTEGER NOT NULL,
    scope_index INTEGER NOT NULL,
    record_index INTEGER NOT NULL,
    point_index INTEGER NOT NULL,
    owner_id TEXT COLLATE "C",
    received_at_us BIGINT NOT NULL,
    stream_id TEXT NOT NULL,
    point_json TEXT NOT NULL,
    PRIMARY KEY(receipt_id, position)
);
CREATE INDEX analytics_metric_stream ON analytics_metric_points(owner_id, stream_id, received_at_us);
UPDATE analytics_schema SET version = 2
        """)
    await validate_schema(connection)


async def validate_schema(connection: AsyncConnection[DictRow]) -> None:
    cursor = await connection.execute("SELECT version FROM analytics_schema")
    if await cursor.fetchall() != [{"version": 2}]:
        raise TelemetryAnalyticsUnavailable("Incompatible analytics schema")
    await connection.execute("""
        SELECT raw.payload_sha256, raw.signal, raw.projection_state, logs.normalization_json,
               leases.available_at_us, facts.activity_json, evidence.disposition, points.stream_id, points.point_json
        FROM analytics_raw_batches raw, analytics_logs logs, analytics_projection_leases leases,
             analytics_activity_facts facts, analytics_projection_evidence evidence, analytics_metric_points points
        LIMIT 0
    """)
