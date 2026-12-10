<script lang="ts">
  import { onMount } from 'svelte';
  import SubpageContainer from '#lib/components/shared/workspace/SubpageContainer.svelte';
  import { browserTelemetrySetupApi } from '#lib/telemetry-setup/infrastructure/api.js';
  import BrowserSetupGuide from './BrowserSetupGuide.svelte';
  import { BrowserInstallationWizardState } from './browser-installation-wizard-state.svelte';
  import McpSetupGuide from './McpSetupGuide.svelte';
  import { InstallationWizardState } from './installation-wizard-state.svelte';
  import { SetupPathState } from './setup-path-state.svelte';
  import type { SetupPath } from './setup-path-state.svelte';
  import { TelemetryInstallerAvailability } from './telemetry-installer-availability.svelte';

  let { installerBaseUrl, mcpEndpointUrl }: { installerBaseUrl: string; mcpEndpointUrl: string } = $props();
  const path = new SetupPathState();
  const browserWizard = new BrowserInstallationWizardState();
  const groupName = $props.id();
  const telemetry = browserTelemetrySetupApi();
  const availability = new TelemetryInstallerAvailability();
  const wizard = new InstallationWizardState(
    () => installerBaseUrl,
    () => availability.available ? telemetry.installClaims : undefined,
    { writeText: (command: string): Promise<void> => navigator.clipboard.writeText(command) }
  );

  onMount((): (() => void) => {
    const controller = new AbortController();
    void availability.load(telemetry.setup, controller.signal);
    return (): void => controller.abort();
  });
</script>

<svelte:head><title>Getting started · Umbod</title></svelte:head>

<SubpageContainer title="Getting started" lede="Connect Umbod to the assistant you use. Choose a setup for your desktop or browser.">
  <div class="setup">
    <fieldset>
      <legend>Choose your setup</legend>
      <div class="choices">
        {@render choice('desktop', 'Desktop', 'Install script', 'Codex · Claude Code')}
        {@render choice('browser', 'Browser', 'Manual download', 'Claude · ChatGPT')}
      </div>
    </fieldset>

    <div class="guide">
      {#if path.selected === 'desktop'}
        <h2>Install on your desktop</h2>
        <McpSetupGuide {wizard} />
      {:else}
        <h2>Set up in your browser</h2>
        <BrowserSetupGuide {installerBaseUrl} {mcpEndpointUrl} wizard={browserWizard} />
      {/if}
    </div>
  </div>
</SubpageContainer>

{#snippet choice(value: SetupPath, title: string, method: string, apps: string)}
  <label class="choice">
    <input type="radio" name={groupName} {value} checked={path.selected === value} onchange={() => path.select(value)} />
    <span class="choice-icon">
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <rect x="3" y="4.5" width="18" height="15" rx="2.5" />
        {#if value === 'desktop'}
          <path d="m7.5 9 2.5 3-2.5 3m5.5 0h3.5" />
        {:else}
          <path d="M3 9h18M6.5 6.8h.1m2.8 0h.1" />
        {/if}
      </svg>
    </span>
    <span class="choice-text"><strong>{title}</strong><span class="method">{method}</span><small>{apps}</small></span>
    <span class="choice-check" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="m6 12 4 4 8-8" /></svg></span>
  </label>
{/snippet}

<style>
  .setup { max-width: 962px; }
  fieldset { border: 0; margin: 0; min-width: 0; padding: 0; }
  legend, h2 { color: var(--admin-ink); font-size: 19px; font-weight: 680; letter-spacing: -.025em; margin: 0 0 12px; padding: 0; }
  .choices { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
  .choice { background: var(--admin-panel); border: 1px solid var(--admin-border); border-radius: var(--admin-radius-panel); cursor: pointer; display: flex; align-items: center; gap: 11px; min-width: 0; padding: 16px; position: relative; }
  .choice:hover { background: var(--admin-hover); }
  .choice:has(:checked) { background: var(--admin-accent-soft); border-color: var(--admin-accent); }
  .choice:has(:focus-visible) { outline: 3px solid var(--admin-focus); outline-offset: 3px; }
  input { height: 1px; opacity: 0; position: absolute; width: 1px; }
  .choice-icon, .choice-check { display: grid; flex: none; place-items: center; border: 1px solid var(--admin-border); }
  .choice-icon { width: 44px; height: 44px; border-radius: 10px; background: var(--admin-sidebar); color: var(--admin-muted); }
  .choice:has(:checked) .choice-icon { background: var(--admin-panel); color: var(--admin-accent-strong); }
  svg { display: block; width: 21px; height: 21px; fill: none; stroke: currentColor; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; }
  .choice-text { display: flex; align-items: center; flex-wrap: wrap; column-gap: 11px; min-width: 0; }
  .choice-text strong { font-size: 16px; font-weight: 680; }
  .method { border: 1px solid var(--admin-border); border-radius: 999px; padding: 1px 8px; background: var(--admin-panel); color: var(--admin-muted); font-size: 11px; font-weight: 650; white-space: nowrap; }
  small { flex-basis: 100%; color: var(--admin-muted); font-size: 13px; }
  .choice-check { width: 19px; height: 19px; margin-inline-start: auto; border-radius: 50%; background: var(--admin-panel); }
  .choice-check svg { visibility: hidden; width: 14px; height: 14px; stroke-width: 2.3; }
  .choice:has(:checked) .choice-check { color: var(--admin-on-action); background: var(--admin-accent); border-color: var(--admin-accent); }
  .choice:has(:checked) .choice-check svg { visibility: visible; }
  .guide { margin-top: 30px; }
  @media (max-width: 880px) { .choices { grid-template-columns: 1fr; } }
</style>
