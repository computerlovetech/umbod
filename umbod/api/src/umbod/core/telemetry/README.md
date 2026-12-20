---
type: Software Module
title: "Telemetry"
description: "Validated export batches, delivery sinks and backend-neutral analytical read contracts."
---

# Files

- [__init__.py](./__init__.py) — Public module exports.
- [adapters/](./adapters/) — In-memory and structured logging sinks.
- [OTLP validation](adapters/otlp_validation.py) — Shared validation of JSON and Protobuf exports.
- [OTLP normalization](adapters/otlp_normalization.py) — Shared log normalization for ingestion and archive replay.
- [analytics/](./analytics/README.md) — Normalized log storage, ownership, archive replay and Activity projection ports.
- [genai/](./genai/README.md) — Versioned GenAI mappings for decoded spans and normalized producer logs.
- [normalization/](./normalization/README.md) — Transport-neutral producer evidence and canonical activity interpretation.
- [reporting/](./reporting/README.md) — Personal reporting scopes, filters, snapshot cursors and measure coverage.
- [models.py](./models.py) — Export batches.
- [Processing](processing.py) — Receipt claims, projection results, fenced publication port and single-receipt processing outcomes.
- [ports.py](./ports.py) — Sink delivery contract.
