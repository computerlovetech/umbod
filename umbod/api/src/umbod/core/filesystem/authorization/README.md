---
type: Software Module
title: "Filesystem authorization"
description: "Namespace-bounded additive permission evaluation and caller-to-principal resolution."
---

# Files

- [__init__.py](./__init__.py) — Public module exports.
- [discovery.py](./discovery.py) — Snapshot permission evaluation across independent directories and operation eligibility.
- [errors.py](./errors.py) — Permission denial.
- [local_resolver.py](./local_resolver.py) — Opt-in local identity mapping.
- [models.py](./models.py) — Resolved identities and decisions.
- [ports.py](./ports.py) — Resolver and authorization contracts.
- [resolver.py](./resolver.py) — Verified identity mapping.
- [recipients.py](./recipients.py) — Observed-user identifiers mapped to existing exact-issuer principals.
- [service.py](./service.py) — Live lineage validation, inherited permissions and the nearest permission boundary.

# Related links

- [Browsing](../browsing/README.md) — Authorized browsing boundary, separate from trusted raw filesystem APIs.
- [Creation](../creation/README.md) — Authorized creation boundary, separate from trusted policy APIs.
