---
type: Software Module
title: UI primitives
description: Domain-independent controls with local interaction state and no actor or API dependencies.
---

# Actions and feedback

- [Button](buttons/Button.svelte) — Native action, shared sizing, variants and tooltip.
- [ButtonLink](buttons/ButtonLink.svelte) — Navigation with the same visual treatment.
- [LoadingButton](buttons/LoadingButton.svelte) — Immediate pending protection and delayed loading feedback.
- [DelayedSpinner](loading/DelayedSpinner.svelte) — Loading indicator with delayed visibility.
- [DelayedLoadingOverlay](loading/DelayedLoadingOverlay.svelte) — Scrim for retained content while the caller blocks interactions.
- [Disclosure](disclosure/Disclosure.svelte) — Local or caller-controlled disclosure with focus restoration.
- [Action tests](buttons/button.dom.test.ts) — Native events, tooltips and delayed loading.

# Inputs

- [Select](selection/Select.svelte) — Controlled button or searchable combobox with dialog-aware popup positioning.
- [Selection state](selection/select-state.svelte.ts) — Current-input selection, cursor navigation and viewport geometry.
- [Selection tests](selection/select.dom.test.ts) — Search, selection, dismissal, keyboard and stale-choice guards.
- [ConfigurationField](fields/ConfigurationField.svelte) — Labelled input with validation and existing-secret handling.
- [WriteOnlyTokenField](fields/WriteOnlyTokenField.svelte) — Password entry with blank-retain or fresh-token guidance.
