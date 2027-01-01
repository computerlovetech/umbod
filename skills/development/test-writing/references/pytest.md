---
type: Test Practices
title: Python test practices (pytest)
description: Pytest test design, ownership, typing, fixtures, in-memory adapters and meaningful boundary coverage.
---

# Python test practices (pytest)

Follow these practices when writing or changing Python tests in this repository (and similar projects using pytest). This skill covers test design and organization, not test execution, runner configuration or benchmarking.

## Test behavior, not the implementation

- Exercise the public operation and observe its result, resulting state or externally visible effects. A different traversal, query plan or helper structure should not require new assertions.
- Prefer real domain logic and existing in-memory adapters. Configure fakes by input or state, not call position. For authorization, deny a specific node rather than the third lookup.
- Keep interaction assertions when the interaction is the guarantee, such as preventing duplicate dispatch. Test explicit performance budgets separately from correctness; allow faster implementations.
- Control time with a clock that advances on demand. Coordinate concurrent operations with events or barriers and bounded waits, not sleeps that assume overlap.
- Keep rejection assertions precise. Prefer stable error types or codes over prose. When existence must stay private, compare denied and missing responses and verify that neither leaks sensitive details.

### Review potential coupling

From the skill directory, run `python3 scripts/check_test_coupling.py PATH [PATH ...]` on Python files or directories with the scanned project’s Python version (Umbod backend: 3.14). The scanner checks syntax without resolving aliases. Findings are review prompts, not a gate; a clean scan does not prove independence.

Review scripted responses (TC01), ordered histories (TC02), exact counts (TC03) and exception wording (TC04). Ask whether a different implementation could honor the contract and still fail the test. Keep checks that enforce a guarantee, such as bounded reads (ADR-009) or request-local coordination (ADR-010).

## 1. Mirror source-module ownership

The test tree must mirror the source package tree. Within the API, paths below `src/` map to the same package paths below `tests/`. Preserve module boundaries such as REST, MCP, core, infrastructure, configuration, hosting and CLI.

- Place tests beside the source module they verify in the mirrored test tree. Classify by the behavior and owning public interface, not incidental imports, transport names in a filename, or the fixture used.
- Keep deeper test directories aligned with the owning source submodule. Do not maintain parallel legacy trees or mix unrelated module tests at the test root.
- Keep module-specific integration and architecture tests within their owning module. Use explicit cross-module or deployment contract locations only when no single source module owns the behavior.
- Keep shared test-only adapters and acceptance drivers in `tests/support/`. Scope fixtures to their consumers and keep root fixtures limited to genuinely suite-wide needs.
- When moving tests, preserve assertions, parametrization and integration boundaries. Update imports, fixture discovery, filesystem-relative lookups, documentation, workflows and architecture-scan paths.
- When splitting or moving tests, relocate each case to its owner instead of copying it. Compare collection before and after to catch unintended deletions or duplicates.

Split unrelated behaviors into separate modules rather than growing a catch-all test file.

---

## 2. Use descriptive test names

Names should read as a **spec**: *under what condition*, *what happens*. Prefer full words over abbreviations.

**Good:**

- `test_get_domain_missing_returns_404`
- `test_list_domains_empty`
- `test_create_entity_type_rejects_duplicate_name_in_same_domain`

**Weak:**

- `test_domains_1`
- `test_error`

Group related names with **classes** (`TestDomainsGet`, `TestDomainsPatch`) when it keeps files scannable.

---

## 3. Keep tests small and focused

Each test should verify **one behavior** (one logical outcome). Share setup via helpers or fixtures, not by chaining many unrelated asserts in one test.

**Arrange through the narrowest suitable interface; act through the interface under test.** For HTTP or MCP tests, create unrelated prerequisites through public runtime services or typed fixtures, not setup requests or raw database writes. Match caller, permissions, policy and revision. Keep real requests for authentication, handoffs and intentional round trips.

```python
def test_patch_domain_updates_display_name(httpx_api: HttpxAgentBackendApi, domain_id: str) -> None:
    r = httpx_api.patch_domain(domain_id, {"display_name": "Beta"})
    assert r.status_code == 200
    assert r.json()["display_name"] == "Beta"
```

**Avoid:** one test that creates, lists, gets, patches, deletes, and asserts fifteen different things.

Use **private factory helpers** (e.g. `_new_domain`) only to return ready-made data; keep assertions in the test body.

---

## 4. Type tests explicitly

Tests are code and follow the same typing standards as production code.

- Annotate **every** test function signature, including the return type (usually `-> None`).
- Annotate **every** fixture signature, including its return/yield type.
- Annotate **every** parameter a test receives from a fixture; don't rely on pytest discovering it untyped.
- Type private helpers (`_new_domain`, `_domain_and_type`, ...) the same way you'd type any other function.

**Good:**

```python
@pytest.fixture
def httpx_api() -> HttpxAgentBackendApi:
    ...


def test_list_domains_empty(httpx_api: HttpxAgentBackendApi) -> None:
    assert httpx_api.list_domains().json() == []
```

**Avoid:** untyped `def test_foo(httpx_api):` — the fixture dependency and the test contract should both be readable from the signature alone.

---

## 5. Build just-enough fixtures and reuse safe setup

A fixture must supply only the setup the requesting test actually needs. Inspect its dependency graph, not only the arguments on the test function.

- Separate state, service, router, client, server registration and full-application fixtures. A test building its own server must not also request a prebuilt server. Pure error-mapping tests should not create databases or provision unrelated services.
- For HTTP or MCP boundary tests, compose the relevant real routes, adapters and security providers using existing production composition helpers. Do not copy substantial application wiring into tests.
- Retain explicit full-application integration tests for mounting, authentication, authorization, CSRF, middleware ordering, lifecycle, transport and error sanitization. An absent route is not evidence of an authorization denial.
- Keep mutable applications, clients, database runtimes, caller state, authorization caches, metrics, settings and environment overrides function-scoped. Cleanup must cover failure paths as well as successful tests.
- Reuse immutable expensive inputs at module or session scope when immutability is established: signing keys, static configuration and parsed immutable schemas. A frozen outer object does not make nested values immutable.
- Reuse worker-owned temporary-directory infrastructure with unique per-test paths where appropriate. Allocate a path separately from creating a file or database; do not request `tmp_path` or prepare storage for tests that do not use it.
- Avoid broad `autouse` fixtures unless every affected test needs the invariant. Keep unavoidable global isolation setup lightweight.
- Put shared fixtures in `conftest.py`; keep module-specific fixtures local. Reuse focused fixture composition rather than duplicating setup or making a catch-all fixture with many mode flags.
- Under xdist, module and session scope are per worker. Shared external resources still require explicit ownership and unique identities.

Do not broaden mutable fixture scope merely because setup is slow. Split reusable preparation from fresh per-test state instead.

---

## 6. Use fakes for external I/O dependencies

For units that depend on external I/O, use existing in-memory implementations or protocol-compatible fakes instead of real integrations. Business-logic tests should use the repository's in-memory persistence runtime, not SQLite or a new imitation of an existing adapter.

- Reuse existing adapters and fakes first. When none fits, write a small fake implementing the collaborator's protocol/ABC.
- Establish in-memory/SQLite parity once through shared database-adapter contract tests. Services and higher-level adapters depending on that database port should rely on the verified contract and run their backend-independent scenarios only against the existing in-memory runtime.
- Do not parameterize business-logic, service, repository or transport tests over in-memory and SQLite merely to repeat database parity coverage. Parameterize domain inputs and meaningful application configurations instead.
- Retain explicit SQLite durability, migrations, encryption, concurrency, corruption and integration checks. Never bypass production durability requirements to make a fixture faster.
- Prefer fakes (stateful, behavior-preserving) over ad-hoc mocks when the test exercises interaction over many calls.
- Keep fakes in the test tree, next to the tests that use them, or in `conftest.py` when shared.
- When a focused test needs private patching, investigate whether the production code is missing a dependency-injection seam. Don’t add abstractions merely to eliminate mocks.

**Good:**

```python
class FakeEntityStore(EntityStore):
    def __init__(self) -> None:
        self._by_id: dict[str, Entity] = {}

    def get(self, entity_id: str) -> Entity | None:
        return self._by_id.get(entity_id)

    def put(self, entity: Entity) -> None:
        self._by_id[entity.id] = entity


def test_service_returns_none_for_missing_entity() -> None:
    service = EntityService(store=FakeEntityStore())
    assert service.get("missing") is None
```

**Avoid:** talking to real HTTP servers, real databases, or the real filesystem from unit tests.

---

## 7. Test edge cases and bad input

Test domain edge cases directly in core. Use HTTP to verify how the API accepts input and presents outcomes, not to repeat every input that produces the same outcome.

**Isolate the rejection.** Start from a valid operation and change only the condition under test. Assert the specific exception or validation error, or the exact HTTP status and public error code when available, not merely a non-success response. If another guard could produce the same error, restore only that condition and show the operation succeeds. For private denials, assert the public error without exposing the hidden reason.

**Examples:**

- List when nothing exists → `[]` and 200.
- `GET` / `PATCH` / `DELETE` on missing id → `404`.
- Invalid body → `400` or `422` as documented by the API.
- Patch with unknown fields or empty object when the API forbids it.

```python
def test_patch_instance_empty_payload_returns_400(
    httpx_api: HttpxAgentBackendApi, domain_id: str, type_id: str, instance_id: str
) -> None:
    r = httpx_api.patch_instance(domain_id, type_id, instance_id, {})
    assert r.status_code == 400
```

---

## 8. Parametrize behaviorally distinct cases

Use **`@pytest.mark.parametrize`** for inputs that exercise different branches, boundaries, or interactions. Keep the test body identical; vary inputs and expected results, not unrelated settings. Use separate tests when setup or assertions differ materially.

Default to one explicit table with IDs that describe what each row covers. Stack parametrization or multiply by a parametrized fixture only when the interaction between axes is part of the behavior under test. Before expanding a matrix, inspect the fixture axes and use `pytest --collect-only` on the affected tests to check the actual case count. Preserve meaningful security cases and supported backend contracts; do not remove coverage merely to improve timings.

**Use backend parametrization only at the database-adapter contract boundary to establish substitutability.** The following round-trip scenario belongs to that contract suite, not to each service or higher-level adapter that uses persistence. Once the in-memory and SQLite database adapters pass the shared contract, run backend-independent consumer tests with in-memory persistence only. Keep separate SQLite tests only when their assertions require actual SQLite behavior, such as durable restart, SQL corruption, migrations, locking or encryption at rest.

```python
@pytest.mark.parametrize(
    "store_factory",
    [InMemoryEntityStore, SqliteEntityStore],
    ids=["inmemory", "sqlite"],
)
def test_store_roundtrips_entity(store_factory: Callable[[], EntityStore]) -> None:
    store = store_factory()
    store.put(Entity(id="a", title="t"))
    assert store.get("a") == Entity(id="a", title="t")
```

---

## 9. Keep test responsibilities at the correct boundary

Search for existing coverage before adding a case. Own business rules and their permutations at the smallest boundary that can detect the failure. At HTTP, MCP, or deployed boundaries, assert what that boundary adds: wire parsing, status or error mapping, authentication, wiring, or cross-process behavior. If two tests would catch the same failure for the same reason, keep the more focused one. If related tests each add a guarantee, preserve that guarantee instead of deleting based on similar assertions.

### Validation and transport coverage

Run validation matrices directly against the real parser, request model, decoder or core service that owns the rule. Use otherwise valid inputs and a passing control so a rejection proves the intended rule. Do not copy validation logic into tests.

Keep representative failures over HTTP or MCP for each distinct wire contract, including binding, error mapping, redaction and rejection without side effects. Keep cases that depend on the transport, such as duplicate headers, malformed bytes, MCP argument coercion or approval continuations.

Before removing a transport case or assertion, run the direct tests that prove the same underlying behavior and identify which surviving tests cover its wire guarantees. If either is missing, add coverage first or retain the case and report the gap.

### When to use FastAPI

Before sending a request, ask: **What failure would a direct call to the core service or REST adapter miss?** If there is none, test directly.

- **Core:** Exercise business rules, domain validation, authorization decisions, state changes, retries and concurrency through public services. Keep the full set of business cases here.
- **REST without a client:** Test request models, command conversion and error mapping directly when they do not depend on routing, middleware or serialization by FastAPI.
- **FastAPI:** Verify path, query, header and body binding, request validation, status codes, serialized responses, safe error details, headers and streaming. Check that the route passes the right caller and inputs to the service. Keep full-application coverage for the wiring and security risks in section 5.

When a route test mixes responsibilities, keep the HTTP assertions. Move missing business cases to core before removing redundant checks. Avoid querying storage or calling a service after a request just to recheck a core rule. Keep a state check when it proves a distinct HTTP guarantee, such as a CSRF rejection preventing a write.

### Subprocess boundaries

Do not embed standalone linting or static-analysis rule validation in application pytest tests through subprocess wrappers.

Application CLI behavior, process isolation, architecture contracts and genuine integration boundaries may still require subprocess tests. Preserve those checks; do not replace them with mocks solely to reduce runtime.

---

## 10. Use mutation feedback during test writing

- Proactively consider bounded mutation testing when writing or strengthening tests, especially for important failure paths, weak assertions or coverage-preserving rewrites. It is available on demand, not required for every edit.
- Follow the [mutation testing guide](../../improve-testability/references/mutation-testing.md) directly; invoking the manual `improve-testability` skill is not required. Python tooling is already a pinned API development dependency.
- Keep mutation testing out of CI and release pipelines. Use it to discover behavioral gaps, not as a mutation-score gate; preserve public test boundaries and ordinary verification.

---

## Quick checklist

- [ ] Test paths mirror the owning source module.
- [ ] Test moves preserve collected cases, fixtures, assertions and path-based contracts.
- [ ] Test and class names state intent without reading the body.
- [ ] One primary behavior per test; helpers/fixtures hold shared setup.
- [ ] Every test, fixture, and helper has type-annotated parameters and return type.
- [ ] Shared fixtures live in `conftest.py`; module-specific fixtures stay in the test module.
- [ ] Fixture dependencies construct only resources exercised by the requesting test.
- [ ] Immutable preparation is reused; mutable applications, clients, persistence and caller state remain isolated.
- [ ] Fixtures own lifecycle and failure-path cleanup, including clients, runtimes, files and environment overrides.
- [ ] Business logic uses existing in-memory implementations; shared parameterized contracts and backend-specific integration checks remain intact.
- [ ] Narrow route fixtures reuse real composition helpers, with explicit full-application security and wiring coverage.
- [ ] Happy path plus at least one edge or error path where risk warrants it.
- [ ] Repetitive domain inputs use `parametrize` instead of copy-paste; backend parametrization is confined to database-adapter parity contracts, not repeated across consumer business scenarios.
- [ ] The owning test covers each behavior; broader tests name a different failure they would catch.
- [ ] Collected matrix rows cover distinct cases; every multiplied axis represents an interaction under test.
- [ ] Standalone static-analysis tools are not executed as part of the application pytest suite.
- [ ] Mutation feedback was considered for important failure paths, weak assertions or coverage-preserving rewrites; any use stayed bounded and on demand.
