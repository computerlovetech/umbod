---
type: Software Module
title: MCP authentication
description: Provider composition, explicit transport authentication, caller capture and OAuth presentation.
---

# Files

- [__init__.py](./__init__.py) — Public provider and transport authentication contracts.
- [agent_tokens.py](./agent_tokens.py) — Public MultiAuth composition and trusted agent credential provenance.
- [caller.py](./caller.py) — Capture authenticated caller identity from the current MCP token.
- [client_storage.py](./client_storage.py) — Encrypted storage for OAuth client registration.
- [consent_screen.py](./consent_screen.py) — Consent presentation, group selection, and FastMCP UI integration.
- [group_consent.py](./group_consent.py) — Group choices, pending approval, and single-use consent decisions.
- [group_scope.py](./group_scope.py) — Effective group selection and membership revalidation policy.
- [debug_middleware.py](./debug_middleware.py) — Allowlisted authentication-presence diagnostics.
- [factory.py](./factory.py) — Configured provider construction.
- [groups.py](./groups.py) — Capture administrator membership from token claims.
- [local_test_auth.py](./local_test_auth.py) — Distinguishes the raw test bearer from credentials issued through local OAuth.
- [capability_permissions.py](./capability_permissions.py) — Rechecks membership and persisted capability access; SDK connectors require exact individual grants.
- [membership.py](./membership.py) — Binds foreground callers, rebuilds scoped subscriber membership for event reads and checks agent grants separately.
- [scoped_consent_store.py](./scoped_consent_store.py) — Pending consent records in FastMCP’s encrypted OAuth storage.
- [scoped_oauth.py](./scoped_oauth.py) — FastMCP adapter for public OIDC callbacks, authorization codes, and refresh.
- [scoped_token.py](./scoped_token.py) — Exposes trusted OAuth group selection for permission checks and subscriber scope capture.
- [transport.py](./transport.py) — Explicit authenticated and unauthenticated transport choices.
