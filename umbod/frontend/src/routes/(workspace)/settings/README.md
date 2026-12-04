---
type: Software Module
title: Account settings routes
description: Personal settings within the authenticated workspace frame.
---

# Files

- [+layout.svelte](./+layout.svelte) — Account settings navigation or Local mode settings without a profile.
- [+page.ts](./+page.ts) — Opens Access tokens instead of a profile in Local mode.
- [+page.svelte](./+page.svelte) — Read-only profile using the effective workspace identity.
- [Access tokens page](./tokens/+page.svelte) — Creation and management of personal access tokens.
- [Settings components](../../../lib/components/settings/README.md) — Profile, account navigation, and token management.
- [settings.test.ts](./settings.test.ts) — Breadcrumbs, destination links, profile visibility and the token anchor.
- [Route tests](../../navigation.test.ts) — Workspace recognition and legacy telemetry redirect.
