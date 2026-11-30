<script lang="ts">
  import { page } from '$app/state';
  import { onMount, tick, untrack } from 'svelte';
  import { parseConnectorCapability } from '#lib/admin/connector-capabilities.js';
  import type { PortableConnectors } from '#lib/admin/portable-connectors/port.js';
  import { connectorWorkspaceHref, portableConfigurationStatus, portableDuplicateReference, type PortableConnectorRow } from '#lib/admin/unified-connectors.js';
  import { useToast } from '#lib/components/feedback/index.js';
  import ModalShell from '#lib/components/shared/ModalShell.svelte';
  import CapabilityDescriptionOverrideModal from '../capability-descriptions/CapabilityDescriptionOverrideModal.svelte';
  import type { AddConnectorState } from '../connectors/add-connector-state.svelte.js';
  import ConnectorCapabilities from '../connectors/ConnectorCapabilities.svelte';
  import ConnectorDetailItem from '../connectors/ConnectorDetailItem.svelte';
  import ConnectorDetailSummary from '../connectors/ConnectorDetailSummary.svelte';
  import ConnectorKindBadge from '../connectors/ConnectorKindBadge.svelte';
  import ConnectorReferenceGroup from '../connectors/ConnectorReferenceGroup.svelte';
  import CopyableValue from '../connectors/CopyableValue.svelte';
  import PublicationConfirmationModal from '../connectors/PublicationConfirmationModal.svelte';
  import UnifiedConnectorWorkspace from '../connectors/UnifiedConnectorWorkspace.svelte';
  import AdminSidebarActionMenu from '../shared/AdminSidebarActionMenu.svelte';
  import Button from '../shared/Button.svelte';
  import LoadingButton from '../shared/LoadingButton.svelte';
  import PortableConnectorConfiguration from './PortableConnectorConfiguration.svelte';
  import PortableConnectorTools from './PortableConnectorTools.svelte';
  import { PortableCapabilityDescriptionSelection } from './portable-capability-description-selection.svelte.js';
  import { PortableConnectorWorkspaceState, type PortableConnectorConfigurationSelection, type PortableConnectorWorkspaceData } from './portable-connector-workspace-state.svelte.js';

  let { data, api, addConnector, configurationSelection, navigate }: {
    data: PortableConnectorWorkspaceData;
    api: PortableConnectors;
    addConnector: AddConnectorState;
    configurationSelection: PortableConnectorConfigurationSelection;
    navigate: (href: string) => Promise<void>;
  } = $props();

  const state = untrack(() => new PortableConnectorWorkspaceState(data, api, () => (page.shallow?.url ?? page.url).href));
  const descriptionSelection = new PortableCapabilityDescriptionSelection();
  const toast = useToast();
  const heading = $props.id();

  onMount(() => {
    const dispose = state.initialize();
    return () => {
      if (state.configuration && configurationSelection.connectorId === state.configuration.connector.id) {
        configurationSelection.close();
      }
      dispose();
    };
  });

  onMount(() => addConnector.registerSetup({
    kind: 'portable',
    nativeAvailable: () => state.data.nativeAvailable,
    nativeUnavailable: () => state.data.unavailableKinds.includes('native'),
    disabled: () => false
  }));

  async function select(row: PortableConnectorRow): Promise<void> {
    if (row.id === state.configuration?.connector.id) return;
    try {
      await navigate(connectorWorkspaceHref(row, state.requestedCapability));
    } catch {
      toast.error('Could not open this portable connector. Try again.');
    }
  }

  async function configure(row: PortableConnectorRow): Promise<void> {
    state.closeActionMenu();
    try {
      if (row.id !== state.configuration?.connector.id) {
        await navigate(connectorWorkspaceHref(row, state.requestedCapability));
      }
      configurationSelection.open(row.id);
    } catch {
      toast.error('Could not open this portable connector. Try again.');
    }
  }

  function editCapabilityDescription(connectorId: string): void {
    state.closeActionMenu();
    descriptionSelection.open(connectorId);
  }

  async function closeConfiguration(connectorId: string): Promise<void> {
    configurationSelection.close();
    await focusActionMenu(connectorId);
  }

  async function focusActionMenu(connectorId: string | undefined): Promise<void> {
    if (connectorId === undefined) return;
    await tick();
    document.getElementById(`${heading}-actions-${connectorId}`)?.querySelector<HTMLButtonElement>('button[aria-haspopup="menu"]')?.focus();
  }
</script>

{#if descriptionSelection.connectorId}
  <CapabilityDescriptionOverrideModal kind="portable" connectorId={descriptionSelection.connectorId}
    close={() => { void focusActionMenu(descriptionSelection.close()); }} />
{/if}

{#if state.pendingPublication}
  {@const pending = state.pendingPublication}
  <PublicationConfirmationModal
    open={true}
    title={`${pending.action} ${pending.connectorName}?`}
    message={`Please confirm that you want to ${pending.action.toLowerCase()} the portable connector ${pending.connectorName}.`}
    confirmLabel={pending.action}
    onconfirm={() => { void focusActionMenu(state.confirmPublication()); }}
    oncancel={() => { void focusActionMenu(state.cancelPublication()); }}
  />
{/if}

<UnifiedConnectorWorkspace
  kind="portable"
  items={state.items}
  unifiedRows={state.data.unifiedRows}
  unavailableKinds={state.data.unavailableKinds}
  selectedId={state.configuration?.connector.id}
  detailLabel="Portable connector detail"
  onselect={select}
>
  {#snippet metadata(row)}
    {@const reference = portableDuplicateReference(row, state.items)}
    {@const publication = row.id === state.configuration?.connector.id ? state.runtime?.publicationStatus : undefined}
    <ConnectorKindBadge label="Portable" />
    <span class="connector-meta">{publication ? `${publication} · ` : ''}{portableConfigurationStatus(row.configured)}{reference ? ` · ${reference}` : ''}</span>
  {/snippet}
  {#snippet actions(row)}
    <div id={`${heading}-actions-${row.id}`}>
      <AdminSidebarActionMenu open={state.actionMenuConnectorId === row.id} label={`Open actions for ${row.name}`} tooltip="Connector actions"
        onopenchange={(open) => state.setActionMenuOpen(row.id, open)}>
        {#snippet menu()}
          {@const runtime = state.publicationRuntimeFor(row.id)}
          {@const action = runtime?.publicationAction}
          <Button variant="unstyled" type="button" role="menuitem" onclick={() => configure(row)}>Configure</Button>
          <Button variant="unstyled" type="button" role="menuitem" onclick={() => editCapabilityDescription(row.id)}>Edit capability description</Button>
          {#if runtime && action}
            <LoadingButton variant="unstyled" type="button" role="menuitem" label={action}
              loading={runtime.isSavingPublication()} loadingLabel="Updating publication"
              disabled={runtime.controlsDisabled} onclick={() => state.requestPublication(row, action)} />
          {/if}
        {/snippet}
      </AdminSidebarActionMenu>
    </div>
  {/snippet}
  {#snippet detail()}
    {#if state.configuration && state.tools && state.runtime}
      {@const connector = state.configuration.connector}
      {@const runtime = state.runtime}
      {@const tools = state.tools}
      <ConnectorDetailSummary headingId={heading} title={connector.name} publicationStatus={runtime.publicationStatus}>
        {#snippet description()}<p>{connector.description}</p>{/snippet}
        {#snippet statusOverview()}
          <div class="status">
            <ConnectorKindBadge label="Portable" />
            <span>{portableConfigurationStatus(connector.configured)}</span>
            {#if runtime.readiness}<span>{runtime.readiness}</span>{/if}
            <a href="/admin/access/permissions/connectors">Manage access</a>
          </div>
          {#if runtime.status === 'loading'}
            <p class="runtime-feedback" role="status">Loading runtime state…</p>
          {:else if runtime.status === 'expired'}
            <p class="runtime-feedback error" role="alert">Sign in again to manage this runtime.</p>
          {:else if runtime.status === 'denied'}
            <p class="runtime-feedback error" role="alert">You do not have permission to manage this runtime.</p>
          {:else if runtime.status === 'failed' || runtime.status === 'unconfirmed'}
            <div class="runtime-feedback">
              <span class="error" role="alert">
                {runtime.status === 'unconfirmed' ? 'Could not confirm the runtime change.' : (runtime.error ?? 'Could not load the runtime state.')}
              </span>
              <Button variant="secondary" size="compact" onclick={runtime.load}>Reload runtime</Button>
            </div>
          {/if}
        {/snippet}
        {#snippet technicalDetails()}
          <ConnectorReferenceGroup title="Identity">
            <ConnectorDetailItem label="Connector ID" variant="detail"><CopyableValue value={connector.id} inlineLabel="connector ID" /></ConnectorDetailItem>
          </ConnectorReferenceGroup>
        {/snippet}
        <ConnectorCapabilities selected={parseConnectorCapability(state.requestedCapability)}
          counts={{ tools: tools.count, prompts: 0, resources: 0 }} currentUrl={new URL((page.shallow?.url ?? page.url).href)}>
          {#snippet children(activeCapability)}
            {#if activeCapability === 'tools'}
              <PortableConnectorTools state={tools} {runtime} />
            {:else}
              {@const label = activeCapability === 'prompts' ? 'Prompts' : 'Resources'}
              <h3 class="empty-capability-heading">{label}</h3>
              <p class="empty">Portable connectors do not support {activeCapability}.</p>
            {/if}
          {/snippet}
        </ConnectorCapabilities>
        {#if configurationSelection.connectorId === connector.id}
          <ModalShell title="Configure connector" titleId={`${heading}-configure`}
            close={() => { void closeConfiguration(connector.id); }} closeDisabled={state.configuration.saveStatus === 'saving'} --modal-overflow="auto">
            <PortableConnectorConfiguration state={state.configuration} onsaved={() => { void closeConfiguration(connector.id); }} />
          </ModalShell>
        {/if}
      </ConnectorDetailSummary>
    {:else}
      <p class="empty">No submitted portable connector selected.</p>
    {/if}
  {/snippet}
</UnifiedConnectorWorkspace>

<style>
  .empty { color: var(--admin-muted); }
  .empty-capability-heading { font-size: 1rem; margin: 0 0 .875rem; }
  .runtime-feedback { align-items: center; color: var(--admin-muted); display: flex; flex-wrap: wrap; font-size: .8125rem; gap: .75rem; margin-top: .75rem; }
  .error { color: var(--admin-danger); }
  .status a { color: var(--admin-accent); }
  .status { align-items: center; color: var(--admin-muted); display: flex; flex-wrap: wrap; font-size: .8125rem; gap: .5rem 1rem; margin-top: 1rem; }
</style>
