---
type: Software Module
title: Outbound HTTP
description: Shared asynchronous HTTP client creation and bounded JSON reads.
---

# Files

- [__init__.py](./__init__.py) — Public HTTP infrastructure exports.
- [client.py](./client.py) — Outbound client factory with HTTPX by default, opt-in HTTPX2, and bounded JSON reads.
- [httpx_client.py](./httpx_client.py) — Shared proxy for both backends with streaming, redirect policy, error translation, and cleanup.
- [propagation.py](./propagation.py) — Per-send client spans and traceparent filtering for HTTPX, HTTPX2 and downstream MCP, excluding signed requests.
- [logging.py](./logging.py) — Projects HTTPX and HTTPX2 responses to bounded method, status and protocol fields without logging URLs.
- [HTTP port](../../core/network/http.py) — Library-neutral request, response, and client contracts.
