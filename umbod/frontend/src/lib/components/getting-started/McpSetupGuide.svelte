<script lang="ts">
  import { onDestroy } from 'svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import SetupWizardFrame from './SetupWizardFrame.svelte';
  import type { InstallationStep, InstallationWizardState } from './installation-wizard-state.svelte';
  import { installationPlatforms, installationHarnesses } from './plugin-installation-state.svelte';

  let { wizard }: { wizard: InstallationWizardState } = $props();
  const identifier = $props.id();

  $effect(() => wizard.discardObsoleteCommand());
  onDestroy(() => wizard.resetCommand());

</script>

<SetupWizardFrame label="Harness setup guides" railLabel="Installer steps" steps={wizard.steps} step={wizard.step}
  stepNumber={wizard.stepNumber} summary={wizard.summary} goTo={(id: InstallationStep) => wizard.goTo(id)}
  back={wizard.step.id === 'platform' ? undefined : () => wizard.back()}
  advance={wizard.step.id === 'review' ? undefined : () => wizard.continue()}>
  {#if wizard.step.id === 'platform'}
    <fieldset class="choices" style:--columns={3}>
      <legend class="visually-hidden">Platform</legend>
      {#each installationPlatforms as platform (platform.id)}
        {@render choice('platform', platform.id, platform.label, platform.shell, wizard.installation.platform === platform.id, () => wizard.selectPlatform(platform.id), platform.icon)}
      {/each}
    </fieldset>
  {:else if wizard.step.id === 'harness'}
    <fieldset class="choices">
      <legend class="visually-hidden">Harness</legend>
      {#each installationHarnesses as harness (harness.value)}
        {@render choice('harness', harness.value, harness.label, undefined, wizard.installation.harness === harness.value, () => wizard.selectHarness(harness.value), harness.icon)}
      {/each}
    </fieldset>
  {:else if wizard.step.id === 'telemetry'}
    <fieldset class="choices">
      <legend class="visually-hidden">Telemetry</legend>
      {@render choice('telemetry', 'skip', 'Without telemetry', 'Leave telemetry settings unchanged.', !wizard.includesLogs, () => wizard.selectTelemetry('skip'))}
      {@render choice('telemetry', 'logs', 'With telemetry', wizard.installation.harness === 'codex' ? 'Review and optionally save Umbod as the default logs destination in Codex.' : 'Configure Claude Code to send logs to Umbod after restart.', wizard.includesLogs, () => wizard.selectTelemetry('logs'))}
    </fieldset>
  {:else}
    <dl class="summary">
      {#each wizard.steps as step (step.id)}
        {#if wizard.summary[step.id]}
          <div><dt>{step.label}</dt><dd>{wizard.summary[step.id]}</dd></div>
        {/if}
      {/each}
    </dl>
    <div class="install-card">
      <div class="command-heading"><h3>Install command</h3><span>{wizard.commandShell}</span></div>
      <pre class="install-command"><code>{wizard.commandPreview}</code></pre>
      <div class="command-actions">
        <Button disabled={wizard.isCopyPending} onclick={() => wizard.copyCommand()}>{wizard.copyLabel}</Button>
        {#if wizard.canRevealCommand}
          <Button variant="quiet" aria-pressed={wizard.isCommandRevealed} onclick={() => wizard.toggleCommandVisibility()}>
            {wizard.isCommandRevealed ? 'Hide setup code' : 'Show full command'}
          </Button>
          <Button variant="quiet" onclick={() => wizard.resetCommand()}>Reset command</Button>
        {/if}
      </div>
      <div class="command-instructions">
        <p>Paste into {wizard.installation.platform === 'windows' ? 'PowerShell' : 'Terminal'}.{wizard.includesLogs ? ' Use once within 10 minutes.' : ''}</p>
        <div role="status">{#if wizard.commandStatus}<p>{wizard.commandStatus}</p>{/if}</div>
      </div>
      {#if wizard.commandError}<p class="error" role="alert">Could not prepare your install command.</p>{/if}
    </div>
  {/if}
</SetupWizardFrame>

{#snippet choice(group: string, value: string, label: string, hint: string | undefined, checked: boolean, select: () => void, icon?: string)}
  <label class="choice">
    {#if icon}
      <img src={icon} alt="" width="24" height="24" />
    {:else if group === 'telemetry'}
      <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
        {#if value === 'logs'}<path d="M6 3h8l4 4v14H6zm8 0v5h4m-9 4h6m-6 4h6" />
        {:else}<circle cx="12" cy="12" r="8" /><path d="m6.3 6.3 11.4 11.4" />{/if}
      </svg>
    {/if}
    <span><strong>{label}</strong>{#if hint}<small>{hint}</small>{/if}</span>
    <input type="radio" name={`${identifier}-${group}`} {value} {checked} onchange={select} />
  </label>
{/snippet}

<style>
  small { display: block; font-weight: 400; color: var(--admin-muted); }
  h3, p { margin: 0; }
  h3 { font-size: 18px; }
  p { color: var(--admin-muted); font-size: 14px; line-height: 1.6; }
  .choices, .summary { display: grid; grid-template-columns: repeat(var(--columns, 2), minmax(0, 1fr)); gap: 10px; margin: 16px 0 0; padding: 0; border: 0; min-inline-size: 0; }
  .choice { display: flex; align-items: flex-start; gap: 10px; border: 1px solid var(--admin-border); border-radius: var(--admin-radius); padding: 12px; cursor: pointer; }
  .choice:hover { background: var(--admin-hover); }
  .choice:has(:checked) { border-color: var(--admin-accent); background: var(--admin-accent-soft); color: var(--admin-accent-strong); }
  .choice input { flex: none; margin: 4px 0 0 auto; accent-color: var(--admin-accent); }
  .choice img, .choice svg { flex: none; width: 24px; height: 24px; object-fit: contain; }
  .choice svg { fill: none; stroke: currentColor; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; }
  .install-command { box-sizing: border-box; width: 100%; min-width: 0; margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; background: var(--admin-soft); border: 1px solid var(--admin-border); border-radius: var(--admin-radius); padding: 0.8rem; font-family: var(--admin-mono); font-size: 0.8rem; }
  .install-command code { font-family: inherit; white-space: inherit; user-select: all; }
  .choice:has(:focus-visible) { outline: 3px solid var(--admin-focus); outline-offset: 3px; }
  .summary { --columns: 3; }
  .summary div { border: 1px solid var(--admin-border); border-radius: var(--admin-radius); padding: 9px 12px; }
  .summary dt { font-size: 12px; color: var(--admin-muted); }
  .summary dd { margin: 0; font-weight: 650; }
  .install-card { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; min-width: 0; margin-top: 20px; padding: 16px; border: 1px solid var(--admin-border); border-radius: var(--admin-radius-panel); }
  .command-heading { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; width: 100%; }
  .command-heading span { color: var(--admin-muted); font-size: 13px; }
  .error { color: var(--admin-danger-text); }
  .command-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
  .command-instructions [role='status'] p { margin-top: 4px; }
  .visually-hidden { position: absolute; width: 1px; height: 1px; padding: 0; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
  @media (max-width: 850px) { .choices { grid-template-columns: 1fr; } }
  @media (max-width: 650px) {
    .summary { grid-template-columns: 1fr; }
  }
</style>
