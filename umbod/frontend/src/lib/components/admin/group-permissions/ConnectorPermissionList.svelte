<script lang="ts">
  import { isSdkGrant, type ConnectorPermissionTarget } from '#lib/admin/group-permissions.js';
  import Checkbox from '#lib/components/shared/Checkbox.svelte';
  import AdminToggle from '#lib/components/admin/shared/AdminToggle.svelte';
  import ConnectorIcon from '#lib/components/domains/connectors/ConnectorIcon.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import AdminRecordList from '../shared/AdminRecordList.svelte';
  import ConnectorCapabilityPicker from './ConnectorCapabilityPicker.svelte';
  import type { ConnectorEditor } from './connector-editor.svelte';

  let { state }: { state: ConnectorEditor } = $props();
  const group = $derived(state.group);
  const id = $props.id();
  const panelId = (connector: ConnectorPermissionTarget): string => `${id}-details-${encodeURIComponent(connector.id)}`;
</script>

<AdminRecordList --record-actions-width="7rem" items={state.connectors} keyOf={(connector: ConnectorPermissionTarget): string => connector.id}
  label="Connectors" recordHeading="Connector" detailHeading="Capabilities"
  actionsHeading={group ? 'Access' : 'Direct access'} emptyMessage="No connectors available" busy={state.saving} striped>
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
    {@const inactiveCount = group?.inactiveCapabilityGrants(connector).length ?? 0}
    <span class="value">{state.grantedCapabilityCount(connector.id)}/{connector.capabilities.length + inactiveCount} {group ? 'granted' : 'effective'}</span>
  {/snippet}
  {#snippet actions(connector: ConnectorPermissionTarget)}
    {#if !group}
      {@const count = connector.capabilities.filter(({ kind, key }) => state.capabilityIsGranted({ connectorId: connector.id, kind, key })).length}
      <Checkbox inline id={panelId(connector) + '-direct'} label={`${count}/${connector.capabilities.length} direct`}
        aria-label={`All direct capabilities for ${connector.displayName}`} disabled={state.saving || state.conflict}
        checked={count === connector.capabilities.length} indeterminate={count > 0 && count < connector.capabilities.length}
        onchange={(event: Event) => state.setCapabilityPermissions(connector.id, connector.capabilities, (event.currentTarget as HTMLInputElement).checked)} />
    {:else if isSdkGrant(connector.id)}
      <span class="value">Per capability</span>
    {:else}
      {@const granted = state.connectorIsGranted(connector.id)}
      <div class="access">
        <AdminToggle checked={granted} ariaLabel={`Access to ${connector.displayName}`} disabled={state.saving}
          onchange={(event: Event) => group.setConnectorPermission(connector.id, (event.currentTarget as HTMLInputElement).checked)} />
        <span>{granted ? 'Granted' : 'No access'}</span>
      </div>
    {/if}
  {/snippet}
  {#snippet expandedContent(connector: ConnectorPermissionTarget)}
    <div id={panelId(connector)} hidden={state.expandedConnectorId !== connector.id}>
      {#if state.expandedConnectorId === connector.id}
        {@const granted = state.connectorIsGranted(connector.id)}
        {@const sdk = isSdkGrant(connector.id)}
        {@const editable = !group || granted || connector.personal || sdk}
        {@const inactive = group?.inactiveCapabilityGrants(connector) ?? []}
        <div class="detail">
          {#if group && sdk && group.selectedConnectorIds.has(connector.id)}
            <div class="heading">
              <span>Inactive connector-wide grant</span>
              <Button variant="secondary" disabled={state.saving} aria-label={`Revoke legacy grant for ${connector.displayName}`}
                onclick={(): void => group.setConnectorPermission(connector.id, false)}>Revoke</Button>
            </div>
          {:else if group && !sdk && !granted}
            <p>{connector.personal ? 'Tool permissions do not grant connector access. Users need both to use active tools.' : 'Grant connector access to assign capabilities.'}</p>
          {/if}
          {#if editable && connector.capabilities.length}
            <ConnectorCapabilityPicker {state} {connector} />
          {:else if editable && !inactive.length}
            <p>No capabilities available</p>
          {/if}
          {#if group && inactive.length}
            <h4>Inactive {sdk ? 'capabilities' : 'tools'} with saved permissions</h4>
            {#each inactive as grant (`${grant.kind}:${grant.key}`)}
              <div class="heading">
                <code>{sdk ? `${grant.kind}: ` : ''}{grant.key}</code>
                <Button variant="secondary" disabled={state.saving} aria-label={`Revoke ${sdk ? `${grant.kind} ` : ''}${grant.key} permission`}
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
  .detail {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 1rem;
    border-top: 1px solid var(--admin-border);
    padding: 1.25rem;
  }
  .heading { justify-content: space-between; flex-wrap: wrap; }
  h4, p { margin: 0; }
  @container (max-width: 39rem) {
    .detail { padding: .875rem; }
  }
</style>
