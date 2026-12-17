<script lang="ts">
  import { isPortableGrant, type ConnectorPermissionTarget } from '#lib/admin/group-permissions.js';
  import AdminToggle from '#lib/components/admin/shared/AdminToggle.svelte';
  import ConnectorIcon from '#lib/components/domains/connectors/ConnectorIcon.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import AdminRecordList from '../shared/AdminRecordList.svelte';
  import SegmentedRadio from '#lib/components/shared/SegmentedRadio.svelte';
  import ConnectorCapabilityPicker from './ConnectorCapabilityPicker.svelte';
  import type { GroupPermissionsState } from './group-permissions-state.svelte';

  let { state }: { state: GroupPermissionsState } = $props();
  const id = $props.id();
  const panelId = (connector: ConnectorPermissionTarget): string => `${id}-details-${encodeURIComponent(connector.id)}`;
  const labels = { direct: 'Direct', deferred: 'Deferred', code_mode: 'Code Mode' } as const;

  function selectMode(connector: ConnectorPermissionTarget, value: string): void {
    if (value === 'inherit' || value === 'direct' || value === 'deferred' || value === 'code_mode') {
      state.setExposure(connector.id, value);
    }
  }
</script>

<AdminRecordList --record-actions-width="7rem" items={state.connectors} keyOf={(connector: ConnectorPermissionTarget): string => connector.id}
  label="Connectors" recordHeading="Connector" detailHeading="Tool exposure" secondaryHeading="Capabilities"
  actionsHeading="Access" emptyMessage="No connectors available" busy={state.saving} striped>
  {#snippet identity(connector: ConnectorPermissionTarget)}
    <Button variant="unstyled" class="connector-trigger" type="button" aria-label={`Capabilities for ${connector.displayName}`}
      aria-expanded={state.expandedConnectorId === connector.id} aria-controls={panelId(connector)}
      onclick={() => state.toggleConnectorExpansion(connector.id)}>
      <ConnectorIcon label={connector.displayName} dataUrl={connector.iconUrl} />
      {connector.displayName}
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m7 10 5 5 5-5" /></svg>
    </Button>
  {/snippet}
  {#snippet detail(connector: ConnectorPermissionTarget)}
    {@const mode = state.exposureMode(connector)}
    <span class="value">
      {#if connector.exposure && connector.capabilities.some((item) => item.kind === 'tool')}
        {mode === 'inherit' ? `${labels[connector.exposure.policy.mode]} · Default` : labels[mode]}
      {:else}
        —
      {/if}
    </span>
  {/snippet}
  {#snippet secondary(connector: ConnectorPermissionTarget)}
    {@const inactiveCount = state.grantsEveryTool(connector.id) ? 0 : state.inactiveToolGrants(connector).length}
    <span class="value">{state.grantedCapabilityCount(connector.id)}/{connector.capabilities.length + inactiveCount} granted</span>
  {/snippet}
  {#snippet actions(connector: ConnectorPermissionTarget)}
    {@const granted = state.connectorIsGranted(connector.id)}
    <div class="access">
      <AdminToggle checked={granted} ariaLabel={`Access to ${connector.displayName}`} disabled={state.saving}
        onchange={(event: Event) => state.setConnectorPermission(connector.id, (event.currentTarget as HTMLInputElement).checked)} />
      <span>{granted ? 'Granted' : 'No access'}</span>
    </div>
  {/snippet}
  {#snippet expandedContent(connector: ConnectorPermissionTarget)}
    <div id={panelId(connector)} hidden={state.expandedConnectorId !== connector.id}>
      {#if state.expandedConnectorId === connector.id}
        {@const granted = state.connectorIsGranted(connector.id)}
        {@const portable = isPortableGrant(connector.id)}
        {@const editable = granted || connector.personal || portable}
        {@const inactive = state.inactiveToolGrants(connector)}
        {@const mode = state.exposureMode(connector)}
        {@const hasTools = connector.capabilities.some((capability) => capability.kind === 'tool')}
        {@const defaultMode = connector.exposure ? labels[connector.exposure.policy.mode] : ''}
        <div class="detail">
          {#if connector.description}<p>{connector.description}</p>{/if}
          {#if portable}
            <p>{state.grantsEveryTool(connector.id) ? 'Connector access includes all current and future tools.' : 'Individual selections grant only the selected tools.'}</p>
          {:else if !granted}
            <p>{connector.personal ? 'Tool permissions do not grant connector access. Users need both to use active tools.' : 'Grant connector access to assign capabilities.'}</p>
          {/if}
          {#if connector.exposure && (hasTools || mode !== 'inherit' || state.savedMode(connector) !== 'inherit')}
            <div class="exposure">
              <div class="heading"><h4>Tool exposure</h4><span>{connector.directOnly ? 'File uploads require Direct' : `Connector default: ${defaultMode}`}</span></div>
              <SegmentedRadio accessibleName={`Tool exposure for ${connector.displayName}`} layout="cards"
                value={mode} disabled={state.saving} onchange={(value: string) => selectMode(connector, value)}
                options={[
                  { value: 'inherit', label: 'Use default', description: `Inherit ${defaultMode}` },
                  { value: 'direct', label: labels.direct, description: 'Call tools by name' },
                  { value: 'deferred', label: labels.deferred, description: 'Search, then call', disabled: connector.directOnly === true },
                  { value: 'code_mode', label: labels.code_mode, description: 'Search, then run code', disabled: connector.directOnly === true }
                ]} />
            </div>
          {/if}
          {#if editable && connector.capabilities.length}
            <ConnectorCapabilityPicker {state} {connector} />
          {:else if editable && !inactive.length}
            <p>No capabilities available</p>
          {/if}
          {#if inactive.length}
            <h4>Inactive tools with saved permissions</h4>
            {#each inactive as grant (grant.key)}
              <div class="heading">
                <code>{grant.key}</code>
                <Button variant="secondary" disabled={state.saving} aria-label={`Revoke ${grant.key} permission`}
                  onclick={() => state.setCapabilityPermission(grant, false)}>Revoke</Button>
              </div>
            {/each}
          {/if}
        </div>
      {/if}
    </div>
  {/snippet}
</AdminRecordList>

<style>
  :global(button.connector-trigger) {
    align-items: center;
    background: transparent;
    border: 0;
    border-radius: 4px;
    color: var(--admin-ink);
    cursor: pointer;
    display: flex;
    font: inherit;
    min-height: 2rem;
    padding: 0;
    font-size: .9375rem;
    font-weight: 600;
    gap: .5rem;
    overflow-wrap: anywhere;
    text-align: start;
    width: 100%;
  }
  :global(button.connector-trigger:hover) { color: var(--admin-accent); }
  :global(button.connector-trigger:focus-visible) { outline: 3px solid var(--admin-focus); outline-offset: 2px; }
  svg { margin-inline-start: auto; flex: none; width: 1rem; height: 1rem; fill: none; stroke: currentColor; stroke-width: 1.5; }
  :global(button.connector-trigger[aria-expanded="true"]) svg { transform: rotate(180deg); }
  .value, .heading, p { color: var(--admin-muted); font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
  .value, .access, .detail { font-size: .8125rem; }
  .access, .heading { display: flex; align-items: center; gap: .625rem; }
  .access { width: 100%; justify-content: space-between; }
  h4 { color: var(--admin-ink); font-size: .9375rem; font-weight: 600; }
  .detail, .exposure { display: grid; grid-template-columns: minmax(0, 1fr); gap: 1rem; }
  .detail { border-top: 1px solid var(--admin-border); padding: 1.25rem; }
  .heading { justify-content: space-between; flex-wrap: wrap; }
  h4, p { margin: 0; }
  @container (max-width: 39rem) {
    .detail { padding: .875rem; }
  }
</style>
