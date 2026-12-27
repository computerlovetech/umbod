<script lang="ts">
  import { goto, replaceState } from '$app/navigation';
  import { page } from '$app/state';
  import { tick } from 'svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import PlusIcon from '#lib/components/shared/PlusIcon.svelte';
  import SetupProgress from '../shared/SetupProgress.svelte';
  import ModalShell from '../../shared/ModalShell.svelte';
  import { useToast } from '../../feedback/index.js';
  import { connectorSetupSteps, connectorSetupTypeStep } from './connector-setup-steps.js';
  import { mcpSetupHref, connectorWorkspaceHref, connectorWorkspacePath, sdkOrigin, sdkDuplicateReference, resolveConnectorWorkspaceLocation, type SdkConnectorRow, type UnifiedConnectorKind, type UnifiedConnectorRow } from '#lib/admin/unified-connectors.js';
  import ConnectorIcon from '#lib/components/domains/connectors/ConnectorIcon.svelte';
  import type { AddConnectorState } from './add-connector-state.svelte';

  let { state: picker, unifiedRows = [], unavailableKinds = [] }: {
    state: AddConnectorState;
    unifiedRows?: readonly UnifiedConnectorRow[];
    unavailableKinds?: readonly UnifiedConnectorKind[];
  } = $props();
  const sdkRows = $derived(picker.sdkRows(unifiedRows));
  const unconfigured = $derived(sdkRows.filter((row) => !row.configured));
  const availableSdkRows = $derived(unconfigured.filter((row) => row.availableActions.includes('configure')));
  const entry = $derived(picker.entry);
  const disabled = $derived(entry?.disabled() ?? true);
  const pendingSetup = $derived(page.state.pendingMcpSetup);

  const toast = useToast();
  const id = $props.id();
  const choices: readonly { kind: UnifiedConnectorKind; label: string; description: string }[] = [
    { kind: 'mcp', label: 'MCP server', description: 'Find a server in the official MCP Registry or enter its endpoint URL.' },
    { kind: 'sdk', label: 'SDK connector', description: 'Configure a connector installed on this server or submitted via MCP.' }
  ];
  const selected = $derived(choices.find((choice) => choice.kind === picker.kind));
  const steps = $derived(selected ? connectorSetupSteps(selected.kind, true) : [connectorSetupTypeStep]);

  async function clearPendingSetup(): Promise<void> {
    const remaining = { ...page.state };
    delete remaining.pendingMcpSetup;
    const path = connectorWorkspacePath(page.url);
    if (!path) throw new Error('Pending connector setup is outside the connector workspace.');
    const url = new URL((page.shallow?.url ?? page.url).href);
    await replaceState(resolveConnectorWorkspaceLocation(path, url), remaining);
  }

  function resumeMcpSetup(pending: typeof pendingSetup, ready: boolean): (trigger: HTMLButtonElement) => void {
    return (trigger: HTMLButtonElement): void => {
      if (!pending || !ready) return;
      queueMicrotask(() => {
        const target = picker.entry;
        if (!trigger.isConnected || target?.kind !== 'mcp' || target.disabled() || page.state.pendingMcpSetup !== pending) return;
        const { setupId } = pending;
        void clearPendingSetup().catch(() => {
          toast.error('Could not clear the pending connector setup.');
        });
        if (setupId !== undefined) target.create(trigger, setupId);
        else target.create(trigger);
        picker.close();
      });
    };
  }

  async function next(): Promise<void> {
    const selectedKind = picker.kind;
    const trigger = picker.trigger;
    const target = picker.entry;
    if (!selectedKind || !trigger || !target || picker.handingOff || disabled) return;
    if (selectedKind === 'sdk') {
      picker.chooseSdk();
      return;
    }
    if (target.kind === 'mcp') {
      target.create(trigger);
      picker.close();
      return;
    }
    picker.beginHandoff();
    try {
      await goto(mcpSetupHref(page.shallow?.url ?? page.url), { state: { pendingMcpSetup: {} }, reset: false });
      if (picker.open && page.state.pendingMcpSetup) await clearPendingSetup();
      if (picker.open) toast.error('Connector setup could not be opened. Try again.');
    } catch {
      toast.error('Connector setup could not be opened. Try again.');
    } finally {
      picker.endHandoff();
    }
  }

  async function openSdk(row: SdkConnectorRow): Promise<void> {
    if (picker.handingOff) return;
    const failureMessage = 'Could not open this SDK connector’s configuration. Try again.';
    picker.beginHandoff();
    try {
      const current = picker.entry;
      if (current?.kind !== 'sdk' || current.selectedConnectorId !== row.id) {
        const capability = (page.shallow?.url ?? page.url).searchParams.get('capability');
        await goto(connectorWorkspaceHref(row, capability), { reset: false });
        await tick();
      }
      const destination = picker.entry;
      if (destination?.kind === 'sdk' && destination.selectedConnectorId === row.id && destination.configureSelected()) {
        picker.close();
        return;
      }
      toast.error(failureMessage);
    } catch {
      toast.error(failureMessage);
    } finally {
      picker.endHandoff();
    }
  }
</script>

<Button aria-label="Add connector" disabled={disabled || picker.handingOff} onclick={picker.show} {@attach picker.register} {@attach resumeMcpSetup(pendingSetup, !disabled && entry?.kind === 'mcp')}><PlusIcon />Add connector</Button>

{#if picker.open}
  <ModalShell title="Add connector" titleId={`${id}-title`} close={picker.close} closeDisabled={picker.handingOff} initialFocus="[data-dialog-title]"
    --modal-title-focus-outline="none" --modal-overflow="auto" --modal-width="40rem"
    --modal-background="linear-gradient(135deg, var(--admin-accent-soft), var(--admin-panel) 17rem)" --admin-radius-panel="24px">
    {#if picker.choosingSdk}
      <SetupProgress {steps} current={2} />
      <h3>Choose an SDK connector</h3>
      {#if availableSdkRows.length}
        <ul class="options" aria-label="SDK connectors">
          {#each availableSdkRows as row (row.id)}
            {@const reference = sdkDuplicateReference(row, sdkRows)}
            <li>
              <Button variant="secondary" disabled={picker.handingOff} onclick={() => openSdk(row)}>
                <ConnectorIcon label={row.name} dataUrl={row.iconDataUrl} />
                <span class="option-copy">
                  <strong>{row.name}{reference ? ` · ${reference}` : ''}</strong>
                  <span>{sdkOrigin(row.installation)}</span>
                  <span class="description">{row.description}</span>
                </span>
              </Button>
            </li>
          {/each}
        </ul>
      {:else}
        <p role="status" class="description">
          {#if unavailableKinds.includes('sdk')}
            Could not load SDK connectors.
          {:else if !sdkRows.length}
            No SDK connectors are installed or have been submitted via MCP.
          {:else if !unconfigured.length}
            All SDK connectors are already configured.
          {:else}
            No SDK connectors are eligible for setup.
          {/if}
        </p>
      {/if}
      <footer class="choose-actions"><Button variant="soft" disabled={picker.handingOff} onclick={picker.backToType}>Back</Button></footer>
    {:else}
    {#if selected}
      <SetupProgress {steps} current={1} />
    {:else}
      <div class="initial-progress">
        <SetupProgress {steps} current={1} />
        <svg class="branch-preview" viewBox="0 0 160 30" aria-hidden="true" fill="none">
          <path d="M0 15h18c9 0 9-10 18-10h81M18 15c9 0 9 10 18 10h108" stroke="currentColor" stroke-dasharray="2 3" stroke-linecap="round" />
          <g stroke="currentColor" fill="var(--admin-panel)">
            <circle cx="45" cy="5" r="3.5" /><circle cx="81" cy="5" r="3.5" /><circle cx="117" cy="5" r="3.5" />
            <circle cx="45" cy="25" r="3.5" /><circle cx="81" cy="25" r="3.5" /><circle cx="117" cy="25" r="3.5" /><circle cx="144" cy="25" r="3.5" />
          </g>
        </svg>
      </div>
    {/if}
    <p class="sr-only" role="status">{selected ? `${selected.label} setup: ${steps.length} steps` : 'Choose a connector type to reveal its setup steps.'}</p>
    <h3 id={`${id}-choose`}>Choose a connector type</h3>
    <div class="tiles" role="group" aria-labelledby={`${id}-choose`}>
      {#each choices as choice (choice.kind)}
        <Button variant="secondary" class="connector-type-tile" disabled={picker.handingOff} aria-pressed={picker.kind === choice.kind} onclick={() => picker.select(choice.kind)}>
          <span class="icon" aria-hidden="true">
            <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
              {#if choice.kind === 'sdk'}<path d="M3 8l9-5 9 5v8l-9 5-9-5z M3 8l9 5 9-5 M12 13v8" />
              {:else}<path d="m10 13 4-4 M9 16l-2 2a3.5 3.5 0 0 1-5-5l4-4a3.5 3.5 0 0 1 5 0 M13 8l2-2a3.5 3.5 0 0 1 5 5l-4 4a3.5 3.5 0 0 1-5 0" />{/if}
            </svg>
          </span>
          <strong>{choice.label}</strong>
          <span class="description">{choice.description}</span>
        </Button>
      {/each}
    </div>
    <footer><Button disabled={!selected} aria-disabled={picker.handingOff || undefined} onclick={next}>Next</Button></footer>
    {/if}
  </ModalShell>
{/if}

<style>
  h3 { margin: 0 0 .75rem; font-size: 1.0625rem; letter-spacing: -.02em; }
  .initial-progress { position: relative; }
  .branch-preview { position: absolute; inset: -.15rem auto auto 4rem; width: min(10rem, 60%); height: 1.875rem; color: var(--admin-muted); pointer-events: none; }
  .tiles { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .625rem; }
  .tiles :global(.connector-type-tile) { display: grid; align-content: start; justify-items: start; gap: .5rem; height: auto; min-width: 0; padding: .75rem; border-radius: 16px; border: 1px solid var(--admin-border-strong); text-align: start; white-space: normal; line-height: 1.4; background: var(--admin-soft); }
  .tiles :global(.connector-type-tile:not(:disabled):hover), .tiles :global(.connector-type-tile[aria-pressed='true']) { background: var(--admin-accent-soft); border-color: var(--admin-accent); }
  .description { color: var(--admin-muted); font-size: .75rem; font-weight: 400; }
  .icon { display: grid; place-items: center; width: 2.1rem; aspect-ratio: 1; border: 1px solid var(--admin-accent-border); border-radius: 30%; background: var(--admin-panel); color: var(--admin-accent); }
  footer { display: flex; justify-content: flex-end; margin-top: 1rem; padding-top: .875rem; border-top: 1px solid var(--admin-border); }
  .options { display: grid; gap: .5rem; list-style: none; padding: 0; }
  .options :global(button) { align-items: flex-start; display: flex; gap: .75rem; height: auto; justify-content: flex-start; padding: .75rem; text-align: start; white-space: normal; width: 100%; }
  .option-copy { overflow-wrap: anywhere; display: grid; gap: .25rem; }
  .choose-actions { justify-content: flex-start; }
  .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
  @media (max-width: 32rem) {
    .tiles { grid-template-columns: 1fr; }
    .tiles :global(.connector-type-tile) { grid-template-columns: 2.1rem minmax(0, 1fr); gap: .2rem .6rem; }
    .icon { grid-row: span 2; }
  }
</style>
