---
type: Software Module
title: "Filesystem authorization"
description: "Namespace-bounded additive permission evaluation and caller-to-principal resolution."
---

# Files

- [__init__.py](./__init__.py) — Public module exports.
- [binding.py](./binding.py) — Durable issuance evidence for transfers and confirmations, subject to fresh authorization.
- [discovery.py](./discovery.py) — Additive namespace, owner and ACL evaluation across independent directories.
- [errors.py](./errors.py) — Permission denial.
- [local_resolver.py](./local_resolver.py) — Opt-in local identity mapping.
- [managed.py](./managed.py) — Session-bound actors, credential expiry, validated namespace levels and separately enabled item principals.
- [models.py](./models.py) — Resolved identities and decisions.
- [ports.py](./ports.py) — Resolver and authorization contracts.
- [resolver.py](./resolver.py) — Verified human principals with direct shared namespace rights resolved in the operation session.
- [recipients.py](./recipients.py) — Observed-user identifiers mapped to existing exact-issuer principals.
- [service.py](./service.py) — Live lineage, nearest boundaries, managed share anchors and batched node and parent visibility.

# Related links

- [Browsing](../browsing/README.md) — Authorized browsing boundary, separate from trusted raw filesystem APIs.
- [Creation](../creation/README.md) — Authorized creation boundary, separate from trusted policy APIs.
