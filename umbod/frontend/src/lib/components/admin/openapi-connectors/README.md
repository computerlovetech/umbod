---
type: Software Module
title: OpenAPI connector administration
description: Connector setup and configuration, bearer authentication, and operation catalog presentation.
---

# Setup and configuration

- [Setup and configuration modal](./OpenApiConnectorSetupModal.svelte) — Reviews specification and hostname, collects identity and authentication, and supports reconfiguration.
- [Setup state](./openapi-connector-setup-state.svelte.ts) — Owns the setup stages, source review, and configuration submission.
- [Write-only bearer token field](../shared/WriteOnlyBearerTokenField.svelte) — Shared with Portable; OpenAPI uses blank-retain guidance when a bearer token is stored.

# Catalog and publication

- [Catalog import](./ImportCatalogPanel.svelte) — Imports a JSON specification from a file or HTTPS URL with host approval.
- [Operation catalog](./OpenApiOperationCatalog.svelte) — Presents discovered operations with filtering, pagination, and activation controls.
- [Publication state](./openapi-publication-state.svelte.ts) — Owns OpenAPI capability publication actions and feedback.
