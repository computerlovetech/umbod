---
type: Software Module
title: GenAI activity semantics
description: Maps producer evidence into versioned activity facts without storage or dashboard dependencies.
---

# Contracts

- [Public API](./__init__.py) — Activity mapping entry points and supported domain types.
- [Models](./models.py) — Pinned semantic revision, harness identity, evidence and outcomes.
- [Mapping](./mapping.py) — Scoped identities, time selection and adapter dispatch.
- [Spans](./spans.py) — Standard GenAI operations and Hermes tool aliases.
- [Producer logs](./producer.py) — Interpret versioned producer log evidence.
- [Correlation](./correlation.py) — Scoped operation keys, execution attempts and trace aliases.
- [Aliases](./aliases.py) — Resolve unique span claims over a complete snapshot before filtering; keep contested spans separate.
- [Reconciliation](./reconciliation.py) — Duplicate evidence, outcome precedence and measurement conflicts.
- [Metrics](./metrics.py) — GenAI token streams, delta and cumulative intervals, overlap and partial coverage.
- [Usage](./usage.py) — Inclusive token counts and unavailable measurements.
