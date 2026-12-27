---
type: Software Module
title: SDK target execution
description: Host-selected strategies open isolated dispatch scopes for verified SDK capabilities.
---

# Files

- [ports.py](./ports.py) — Pairs a strategy's invocation input with its scoped dispatch contract.
- [registry.py](./registry.py) — Resolves explicitly registered target kinds by SDK kind ID, trusted host key and exact invocation type.
- [bindings.py](./bindings.py) — Exposes scoped callbacks only after every host-selected strategy opens. Revokes all callbacks before releasing any strategy.
- [origin.py](./origin.py) — Canonical HTTPS origins shared by approved bindings and operator read rules.
- [read_policy.py](./read_policy.py) — Limits prompt and resource requests to approved GETs matching source digest, operation, target and bound origin.
- [http.py](./http.py) — Enforces HTTP target approval, declared operations and per-invocation call budgets.
