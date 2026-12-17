---
type: Software Module
title: Personal OAuth refresh
description: Reservation and provider contracts for refreshing personal OAuth grants.
---

# Files

- [__init__.py](./__init__.py) — Public refresh exports.
- [metrics.py](./metrics.py) — Aggregate renewal attempts and outcomes without connection identifiers.
- [models.py](./models.py) — Refresh reservation state.
- [ports.py](./ports.py) — Refresh storage contracts.
- [provider_models.py](./provider_models.py) — Refresh provider outcomes.
- [provider_ports.py](./provider_ports.py) — Refresh provider contract.
- [service.py](./service.py) — Manual refresh and revision-bound automatic renewal with bounded waiting.
