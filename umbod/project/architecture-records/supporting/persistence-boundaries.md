# Backend-Neutral Persistence Module Boundaries — supporting detail

Supporting details for [ADR-001: Backend-Neutral Persistence Module Boundaries](../ADR-001-backend-neutral-persistence.md). These details describe the accepted boundaries, not implementation or verification status.

## Detailed decision constraints

### Related infrastructure extension

[ADR-006](../ADR-006-filesystem-infrastructure-boundary.md) extends infrastructure placement to concrete filesystem content drivers and their configuration/composition boundary. Its database amendment places namespace/ownership/grant schemas and database-neutral stores in core, over this ADR's shared Database port and existing drivers. It preserves persistence runtime ownership and inward dependency rules; it does not create a separate filesystem database runtime, move domain services into infrastructure, or broaden infrastructure to arbitrary connector adapters.

### Related runtime read-model extension

[ADR-008](../ADR-008-event-synchronized-tool-runtime.md) establishes application-scoped, concurrency-safe tool-runtime projections loaded from this ADR's shared persistence runtime and synchronized through messaging. It extends the application-lifetime rule to those derived read models without changing persistence ownership or allowing caller-bound services, credentials or authorization decisions to become shared runtime state. Discovery reads the runtime projection; authoritative execution checks remain operation-scoped.

### Target module structure

```text
api/src/
├── umbod/
│   ├── core/
│   │   ├── persistence/
│   │   │   ├── ports.py
│   │   │   ├── runtime.py
│   │   │   ├── query.py
│   │   │   ├── schema.py
│   │   │   ├── codecs.py
│   │   │   └── transaction.py
│   │   ├── configuration/persistence/stores/
│   │   ├── publishing/stores/
│   │   ├── capabilities/descriptions/stores/
│   │   ├── activation/stores/
│   │   ├── connectors/
│   │   │   ├── [former in-process plugin module]
│   │   │   ├── openapi/stores/
│   │   │   └── downstream_mcp/stores/
│   │   ├── permissions/stores/
│   │   └── messaging/
│   │       └── stores/
│   │           ├── schema.py
│   │           ├── event_stream.py
│   │           └── checkpoints.py
│   ├── infrastructure/
│   │   └── persistence/
│   │       ├── composition/
│   │       │   ├── provider.py
│   │       │   └── runtime.py
│   │       ├── inmemory/
│   │       │   ├── database.py
│   │       │   └── readiness.py
│   │       ├── sqlite/
│   │       │   ├── database.py
│   │       │   ├── compiler.py
│   │       │   ├── value_mapping.py
│   │       │   ├── readiness.py
│   │       │   └── schema_preparation.py
│   │       └── postgresql/
│   │           └── README.md
│   ├── rest/
│   │   └── composition/
│   │       └── persistence.py
│   └── mcp/
│       └── composition/
│           └── persistence.py
└── messaging/
    ├── models.py
    └── ports.py
```

The PostgreSQL directory is an architectural placeholder only. It must not contain a partial driver, compiler, schema preparation, or runtime branch before PostgreSQL work begins.

### Target architecture

```mermaid
flowchart TB
    subgraph Applications[Application composition roots]
        REST["rest/composition/persistence.py<br/>REST application"]
        MCP["mcp/composition/persistence.py<br/>MCP application"]
    end

    subgraph Composition["infrastructure/persistence/composition/"]
        Provider["ConfiguredPersistenceRuntimeProvider<br/>select backend exactly once"]
        Runtime["PersistenceRuntime<br/>one instance per application"]
        Readiness["PersistenceReadiness<br/>idempotent and concurrency-safe"]
    end

    subgraph CoreKernel["core/persistence/ — backend-neutral kernel"]
        Database["Database / DatabaseSession ports"]
        DSL["typed query, schema, codec,<br/>and transaction DSL"]
    end

    subgraph BoundedContexts["core/&lt;bounded-context&gt;/stores/ — neutral store services"]
        Configuration[Connector configuration]
        Publishing[Connector publishing]
        Activation[Tool activation]
        Overrides[Capability overrides]
        Downstream[Downstream MCP]
        OpenAPI[OpenAPI connectors]
        Permissions[Group permissions]
        MessagingStores["Messaging event stream<br/>and checkpoint stores"]
    end

    subgraph MessagingProtocol["messaging/ — event protocol"]
        MessagingPorts["EventStream and<br/>EventCheckpointStore ports"]
        MessagingModels[MessagingEvent models]
    end

    subgraph Infrastructure["infrastructure/persistence/ — drivers"]
        subgraph InMemory["inmemory/"]
            InMemoryDatabase[InMemoryDatabase]
            InMemoryReadiness[In-memory readiness]
        end

        subgraph SQLite["sqlite/"]
            SQLiteDatabase[SQLiteDatabase]
            SQLiteCompiler[Compiler and value mapping]
            SQLiteReadiness[SQLite readiness]
            SQLiteSchemaPreparation["Current schema preparation"]
        end

        subgraph PostgreSQL["postgresql/ — future sibling"]
            PostgreSQLDriver[Not implemented]
        end
    end

    REST --> Provider
    MCP --> Provider
    Provider --> Runtime
    Runtime --> Database
    Runtime --> Readiness

    Provider --> InMemoryDatabase
    Provider --> SQLiteDatabase
    Provider -. future .-> PostgreSQLDriver
    Readiness --> InMemoryReadiness
    Readiness --> SQLiteReadiness
    SQLiteReadiness --> SQLiteSchemaPreparation

    InMemoryDatabase -. implements .-> Database
    SQLiteDatabase -. implements .-> Database
    SQLiteCompiler --> DSL
    Database --> DSL

    Configuration --> Database
    Publishing --> Database
    Activation --> Database
    Overrides --> Database
    Downstream --> Database
    OpenAPI --> Database
    Permissions --> Database
    MessagingStores --> Database
    MessagingStores -. implements .-> MessagingPorts
    MessagingStores --> MessagingModels

    REST --> Configuration
    REST --> Publishing
    REST --> Activation
    REST --> Overrides
    REST --> Downstream
    REST --> OpenAPI
    REST --> Permissions
    REST --> MessagingStores

    MCP --> Configuration
    MCP --> Publishing
    MCP --> Activation
    MCP --> Overrides
    MCP --> Downstream
    MCP --> OpenAPI
    MCP --> Permissions
    MCP --> MessagingStores
```

Arrows represent allowed compile-time or composition dependencies. Dashed `implements` arrows point from adapters to neutral ports. No dependency may point from the core kernel, a bounded context, or the messaging protocol package into infrastructure.

### Lifecycle and dependency rules

1. REST and MCP each create one `PersistenceRuntime` for their own application lifetime.
2. Lifespan readiness and request-time readiness fallback use the same runtime instance.
3. Backend configuration is consumed only by `ConfiguredPersistenceRuntimeProvider` at the outer composition boundary.
4. Routes, MCP tools, handlers, repositories, and application services receive neutral ports or bounded-context services.
5. Request operation objects remain request-scoped. Concurrency-safe persistence infrastructure and stateless store services may be application-scoped. ADR-008 additionally permits concurrency-safe, event-synchronized tool-runtime read models at application scope; these must not retain caller-bound operation objects, credentials or final authorization decisions.
6. Store constructors accept `Database`; they do not accept paths, backend names, or backend configuration.
7. In-memory stores never create an implicit `InMemoryDatabase` in production composition.
8. SQLite stores never create an implicit `SQLiteDatabase` from a path.
9. Current schema preparation runs through runtime readiness, not individual store constructors.
10. Backend-specific schema preparation may use backend-specific APIs and SQL, and stays within that backend's driver package.
11. Messaging uses neutral ports backed by the runtime database while preserving SQLite ordering, `AUTOINCREMENT`, index, checkpoint, transaction, and JSON representation semantics for the current schema.
12. PostgreSQL will implement the same neutral contracts with an independent compiler and schema preparation; it will not branch inside the SQLite implementation.

### Schema preparation ownership

SQLite runtime readiness owns idempotent preparation of the current application schema, including the tables used for messaging events and checkpoints. Neutral schema declarations describe desired structures; the SQLite driver owns any SQLite-specific constraints, indexes, and compatibility checks. Schema preparation receives the runtime's existing `SQLiteDatabase` and does not create its own database or instantiate operational stores.

Release-to-release database compatibility is not guaranteed. Operators must back up and reset incompatible storage before reuse; startup must not reset it automatically. Legacy upgrades and backfills are not an architectural requirement.

## Implementation sequence

1. Move connector-publication schema preparation to SQLite runtime readiness.
2. Make REST and MCP permission composition consume the runtime database.
3. Centralize current SQLite schema preparation in runtime readiness.
4. Integrate messaging through neutral ports and the runtime-owned database.
5. Remove backend branching and SQLite paths from REST and MCP modules.
6. Remove path-compatible and implicit-database store constructors.
7. Enforce application and request lifetimes through composition tests.
8. Move SQLite-specific identifier rules out of the core DSL.
9. Add architecture tests that enforce the target dependency graph.
10. Add PostgreSQL only after these boundaries are complete.
