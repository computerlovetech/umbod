---
type: Software Module
title: Standalone connector documents
description: Self-contained connector reviews and file uploads outside workspace navigation.
---

# Review

- [Review App](main.ts) — MCP host connection and setup actions.
- [Host view](host-view.ts) — Review routing and workspace origin checks.
- [Review resolver](reviews.ts) — Supported review payloads and rendering.
- [Browser entry](browser/main.ts) — Browser review bootstrap.
- [Browser route](browser/route.ts) — Route handling for standalone reviews.

# Managed upload

- [Upload document](upload/index.html) — Local styles and document entry.
- [Upload App](upload/main.ts) — Embedded MCP client connection.
- [Host events](upload/host.ts) — File controls, lifecycle and app-only submission.
- [Upload session](upload/session.ts) — Picker validation, single-use file selection and byte encoding.
- [Upload interactions](upload/host.dom.test.ts) — Host notifications, user actions, stale selections and safe outcomes.

# Packaging

- [Build tests](build.test.ts) — Single-file output, external resource checks and upload event size budget.
