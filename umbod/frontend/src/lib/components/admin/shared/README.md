---
type: Software Module
title: Shared administration controls
description: Reusable administration presentation and interaction controls.
---

# Selection

- [Select](Select.svelte) — Controlled button or searchable combobox with dialog-aware popup positioning.
- [Select state](select-state.svelte.ts) — Current-input selection, enabled cursor navigation, and viewport geometry.
- [State tests](select-state.test.ts) — Controlled updates, disabled choices, navigation, and placement behavior.
- [DOM tests](select.dom.test.ts) — Mounted search, selection, dismissal, keyboard, and stale-choice guards.
- [Test model](select.test-support.svelte.ts) — Reactive controlled inputs for mounted selection tests.
- [Test harness](SelectTestHarness.test-support.svelte) — Selection inside a dialog form and disableable fieldset.

# Forms and layout

- [Form](Form.svelte) — Scrollable form fields, an optional action footer, and caller-supplied submission handling.
- [Button](Button.svelte) — Native action button with shared sizing and variants, a caller-supplied tooltip, event forwarding, and DOM references.
- [Button tooltip attachment](button-tooltip.ts) — Delayed hover, keyboard focus, dismissal, and viewport-aware placement for Button tooltips.
- [Button link](ButtonLink.svelte) — Native action-like navigation using the same visual rules as Button.
- [Loading button](LoadingButton.svelte) — Button presentation and native integration with delayed feedback and immediate pending protection.
- [Loading overlay](DelayedLoadingOverlay.svelte) — Neutral delayed scrim used for retained Files content; callers separately block pending interactions.
- [Button styling](../../../styles/buttons.css) — Canonical typography, variants, sizing, focus, hover, and disabled rules.
- [Button DOM tests](button.dom.test.ts) — Native action semantics, forwarding, references, attachments, and delayed loading feedback.
- [Button test harness](button.test-support.svelte) — Mounted button, loading button, and link compositions for native behavior checks.
- [Shared modal shell](../../shared/ModalShell.svelte) — Actor-independent native dialog surface with guarded dismissal and initial-focus integration.
- [Configuration field](AdminConfigurationField.svelte) — Configuration input rendering.
- [Write-only bearer token field](WriteOnlyBearerTokenField.svelte) — Shared password entry for OpenAPI and Portable connector authentication with explicit blank-entry guidance.
- [Split workspace](AdminSplitWorkspace.svelte) — Shared master-detail layout.

# Architecture

- [State ownership](../../../../../../project/architecture-records/ADR-011-state-ownership-and-rendering-boundaries.md) — State and rendering responsibilities.
