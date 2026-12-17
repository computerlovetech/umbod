---
type: Software Module
title: "Personal tools"
description: "Private tool inventory discovery, validation and owner-bound execution."
---

# Files

- [__init__.py](./__init__.py) — Public module exports.
- [activation.py](./activation.py) — Connector-wide contract candidates, revision selection and activation commands.
- [contract_validation.py](./contract_validation.py) — Private contract validation and fingerprints.
- [models.py](./models.py) — Owner-snapshot discovery queries, inventories and admission commands.
- [ports.py](./ports.py) — Separate read-only discovery, authoritative admission and runtime contracts.
- [renewal.py](./renewal.py) — Per-operation exchange limit, rejection recovery and renewal outcomes.
- [runtime.py](./runtime.py) — Tool admission, operation-scoped credentials and execution.
- [runtime_models.py](./runtime_models.py) — Token-free authorization bindings, transport targets, calls and results.
- [runtime_ports.py](./runtime_ports.py) — Credential acquisition and downstream transport contracts.
- [schema_validation.py](./schema_validation.py) — Offline schema validation.
- [service.py](./service.py) — Explicit discovery and revision-bound rediscovery after credential renewal.
