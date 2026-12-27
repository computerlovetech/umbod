# Event-Synchronized In-Memory Tool Runtime — supporting detail

Preserved from [ADR-008: Event-Synchronized In-Memory Tool Runtime](../ADR-008-event-synchronized-tool-runtime.md). These details remain part of the accepted record; relocation does not change their authority or claim that implementation or verification is complete.

## Detailed decision constraints

### Runtime contents and discovery boundary

The runtime holds validated tool descriptors, complete capability identities, connector routing metadata, normalized namespace reservations, catalog revisions, publication and activation projections, readiness facts, and capability-description overrides needed for discovery. Build indexes and normalize schemas during loading or reconciliation, not once per returned tool.

Shared discovery must not query persistent connector definitions or catalogs, decrypt credentials, contact downstream services, or reconstruct complete connector catalogs. This includes middleware, fallback component lookup, connector-scoped routing, gateway name validation and nested provider resolution. A lazy or request-local cache over those reads does not satisfy this contract.

Readiness projections contain availability facts, not decrypted credentials or live clients. Runtime tools do not retain caller identity, bearer credentials, approval decisions or a caller-bound authorization evaluator.

Each discovery operation captures a stable shared runtime snapshot and the current caller's membership at its public boundary. Personal discovery additionally uses the bounded owner-specific read described below. Caller filtering remains request-local. Group-grant evaluation must retain the existing current-grant semantics rather than freezing final allow/deny decisions in tool descriptors. Snapshot capture must not move caller capture after asynchronous loading.

### Startup and synchronization

1. Prepare the application's shared persistence runtime and establish the event-stream position needed for a race-free bootstrap.
2. Load and validate the initial runtime projection before declaring MCP discovery ready. Startup must account for changes committed during that load; simply loading and then subscribing can lose events.
3. Consume durable change events through the existing messaging ports, with independently advancing delivery state for every live runtime instance. Workers must not share a consumer cursor that causes one worker to consume another worker's updates.
4. Reconcile all changes that affect discovery: definition creation, edits and deletion; namespace and public-path changes; configuration and credential availability; catalog replacement and rediscovery; publication; activation; group grants; and description overrides.
5. Persist state changes and their durable change events atomically where they share the database. Downstream refresh feeds that same reconciliation path rather than updating an unrelated private cache.
6. Apply changes idempotently, respecting event order and revision semantics. Ignore obsolete updates and remove old names, routes and reservations when identities change. Deletion and unpublication must not leave executable aliases or permit fallback to a conflicting provider.
7. Construct replacement projections completely before publishing them atomically. A request observes a coherent snapshot, not partially updated dictionaries. Do not hold runtime locks while performing persistence or network I/O.
8. Advance checkpoints only after successful application. Retry failures without silently skipping changes. Expose synchronization failures and lag. Until a complete initial projection exists, or when a detected synchronization failure makes availability unsafe, fail closed for affected capabilities rather than serving an unbounded stale authorization view.
9. Shut down synchronization with the owning application. Replay or startup rebuilding restores the projection after restart.

Messaging transport and authoritative data retrieval must remain independent over time. Future adapters and refactors must preserve this separation; changing the bus must not require changing data readers. The event adapter delivers change notifications through the messaging ports; reconciliation loads state through independently configured domain readers. At the time of this decision, the runtime source strategy selected state readers for the former in-process plugins, activation and permissions; downstream and OpenAPI store ports retained their own data-source configuration. Replacing the event adapter must not switch configuration, activation or permission readers, or change execution authorization.

Polling a durable event stream is a valid messaging transport. Periodic full-state reloads may be an explicit recovery mechanism, but TTL caching, timer-only refresh and per-request rebuilding are not substitutes for change-event coverage. The implementation must document its consistency window; this ADR does not claim instantaneous cross-worker revocation.

### Authorization and personal tools

Discovery is not execution authority. Invocation, retained tools and approval continuations must resolve current caller authority and capability availability again at the existing execution boundary. An older discovery snapshot must not bypass revocation, owner disablement, credential changes, catalog revision checks or post-approval admission. Credential retrieval and downstream connections remain operation-scoped.

Personal tool inventories are owner-specific, not entries in the shared public catalog. They are explicitly exempt from mandatory in-memory inventory loading and zero-persistence-I/O discovery. Every worker need not preload all owners or maintain a private inventory projection for inactive users.

Personal discovery may load owner-specific descriptors and connection availability through bounded persistence reads. Capture one coherent, read-only owner-state snapshot per discovery operation and reuse the result while filtering or resolving its tools. Do not reserve the database writer slot, scan all persistent connector definitions, reload a complete owner inventory per tool, retrieve bearer credentials merely to list descriptors, or contact downstream services during listing. Shared connector metadata, namespace reservations, publication, activation and group-grant projections still come from the event-synchronized runtime. Preserve connector-specific permission policies and capture the caller before asynchronous owner-state loading.

Personal descriptors must remain isolated by canonical owner, connector and inventory revision, including concurrent requests. If private metadata is retained beyond an operation, use explicit owner partitions, bounded retention and event-driven invalidation; it must never leak through shared lookup, metrics initialization or a previous caller's cached listing. Availability and inventory expiry must be checked against time even when no change event arrives. If owner state cannot be loaded safely, fail closed for the affected personal capabilities.

The inventory exception does not exempt personal mutations from messaging. Connection enablement and disconnect, authorization replacement, refresh and rejection transitions, private inventory replacement and relevant configuration changes publish durable notifications atomically with their writes. Existing connector-wide notifications may conservatively invalidate affected owner partitions; they must not expose owner identifiers, credentials or private tool descriptors. Consumers reconcile shared projections and invalidate or reconcile any retained affected private metadata before advancing checkpoints. Messaging does not require materializing every owner's inventory on every worker.

The shared namespace index reserves personal connector namespaces independently of owner availability, private inventory, publication and personal-execution feature flags. Preserve mangled-prefix matching, connector-scoped unprefixed reservations, ambiguous-prefix rejection and authoritative resolved-component type checks. Metadata cannot turn a shared component into an authorized personal tool.

Bounded personal discovery reads and authoritative execution checks may perform operation-scoped I/O under their separate contracts. The discovery exception grants no execution authority and does not weaken current admission, post-approval checks or operation-scoped credential retrieval. These boundaries are not permission to reload the shared catalog or scan all definitions per tool. This decision does not replace personal credential, ownership, revision or fingerprint policies, or promote the proposed ADR-002 credential model to Accepted.

## Enforcement and acceptance

Changes to tool registration, discovery, namespace ownership, provider lookup, reconciliation, messaging or invocation admission must be reviewed against this ADR before implementation. Any exception must be explicit in an ADR, not hidden in a connector adapter.

Verification must cover public interfaces and include:

- Shared tools/list and search succeed from the initialized runtime with persistent definition/catalog reads and downstream discovery disabled at the test boundary.
- Increasing tools on one shared connector does not increase definition scans, credential reads or full-catalog reconstruction. Query-count assertions complement latency measurements; elapsed-time thresholds alone are insufficient.
- Personal discovery permits bounded owner-specific persistence reads, but no writer reservations, bearer credential retrieval, downstream discovery, global definition scans or repeated full-inventory loads per returned tool. Verify coherent reads, expiry and owner-state unavailability through public discovery interfaces.
- Every discovery-affecting mutation publishes an atomic, sanitized event and updates affected shared runtime projections in all running instances through messaging without reconnecting clients or relying on a new discovery request to trigger refresh. Personal changes invalidate or reconcile any retained affected private metadata; workers are not required to load inventories for inactive owners.
- Optional private inventory retention remains bounded as user count grows, and eviction cannot expose another owner's data or bypass expiry and invalidation.
- Startup changes, replay, duplicate and obsolete events, failed reconciliation, checkpoint handling, deletion, restart and cancellation preserve the synchronization contract.
- Root and scoped endpoints, direct, deferred and codemode exposure preserve consistent identities and collision handling.
- Concurrent callers and personal inventories remain isolated. Retained tools and approval continuations recheck authority after revocation and inventory changes.
- Protocol discovery timings and synchronization health are observable without tokens, private schemas, owner identifiers or unbounded tool-name metric labels.

Applicable backend, lint, shared Semgrep and Kind runtime checks remain required by AGENTS.md. Acceptance of this decision is not evidence that any verification command has passed; verification results must be reported separately.

## Implementation ownership

`mcp/connectors/downstream_mcp/runtime/` owns the shared downstream snapshot port, loader and in-memory adapter, including namespace reservations. The provider and scoped dispatcher consume initialized snapshots. `mcp/connectors/openapi/discovery_runtime.py` owns the OpenAPI structural projection, with current grants evaluated outside it. The former in-process plugins refreshed registration and search through their runtime registry.

`mcp/messaging/projection.py` owns the single projection consumer. Bootstrap establishes a pre-load event fence, hydrates once, then replays changes committed during loading. Every live application owns independent delivery state. The application lifespan composes reconciliation and failure gating. Event constructors use generic messaging ports; retired connector-specific pollers, typed stream wrappers and route-level publishers are removed rather than retained as parallel paths.

Durable mutation owners append events in their state transaction. Downstream probe admission additionally captures definition, credential, catalog state and durable generation before external I/O; successful and failed results compare that admission inside the applying transaction. Deleted identities retain generation tombstones so an older probe cannot recreate their state.

Personal inventory and availability readers remain in the downstream core store boundary; MCP discovery coordinates their bounded owner-specific reads with the shared runtime snapshot. These readers do not become a second shared catalog or require a new messaging transport. Persistence-backed personal discovery is permitted under the exception, but per-tool inventory rebuilding and discovery-time writer reservations are not legacy paths to preserve.

Query-budget regressions prohibit steady-state shared definition, catalog, credential and publication reads during discovery. Separate personal query-budget and transaction regressions enforce the owner-specific read exception. Invocations of the former in-process plugins and downstream tools rechecked authority after approval, and OpenAPI execution remained authoritative. Module README indexes describe the current entrypoints and ownership.
