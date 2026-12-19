<script lang="ts">
  import ToolExposureEditor from '../tool-exposure/ToolExposureEditor.svelte';
  import { ToolExposureSelection } from '../tool-exposure/tool-exposure-selection.svelte';
  import type { ResolvedPathname } from '$app/types';
  import { beforeNavigate } from '$app/navigation';
  import { page } from '$app/state';
  import { onMount, tick, untrack } from 'svelte';
  import { parseConnectorCapability } from '#lib/admin/connector-capabilities.js';
  import type { PortableConnectors } from '#lib/admin/portable-connectors/port.js';
  import { connectorWorkspaceHref, portableConfigurationStatus, type PortableConnectorRow } from '#lib/admin/unified-connectors.js';
  import { useToast } from '#lib/components/feedback/index.js';
  import ModalShell from '#lib/components/shared/ModalShell.svelte';
  import CapabilityDescriptionOverrideModal from '../capability-descriptions/CapabilityDescriptionOverrideModal.svelte';
  import type { AddConnectorState } from '../connectors/add-connector-state.svelte.js';
  import ConnectorCapabilities from '../connectors/ConnectorCapabilities.svelte';
  import ConnectorDetailItem from '#lib/components/domains/connectors/ConnectorDetailItem.svelte';
  import ConnectorDetailSummary from '#lib/components/domains/connectors/ConnectorDetailSummary.svelte';
  import ConnectorReferenceGroup from '#lib/components/domains/connectors/ConnectorReferenceGroup.svelte';
  import ConnectorStatusOverview from '../connectors/ConnectorStatusOverview.svelte';
  import CopyableValue from '../connectors/CopyableValue.svelte';
  import PublicationConfirmationModal from '../connectors/PublicationConfirmationModal.svelte';
  import UnifiedConnectorWorkspace from '../connectors/UnifiedConnectorWorkspace.svelte';
  import AdminSidebarActionMenu from '../shared/AdminSidebarActionMenu.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import LoadingButton from '#lib/components/primitives/buttons/LoadingButton.svelte';
  import PortableConnectorConfiguration from './PortableConnectorConfiguration.svelte';
  import PortableConnectorTools from './PortableConnectorTools.svelte';
  import PortableConnectorRevisions from './PortableConnectorRevisions.svelte';
  import { PortableCapabilityDescriptionSelection } from './portable-capability-description-selection.svelte.js';
  import { PortableConnectorWorkspaceState, type PortableConnectorConfigurationSelection, type PortableConnectorWorkspaceData } from './portable-connector-workspace-state.svelte.js';
  import { portableDiagnosticMessage } from './portable-runtime-feedback.js';

  let { data, api, addConnector, configurationSelection, navigate }: {
    data: PortableConnectorWorkspaceData;
    api: PortableConnectors;
    addConnector: AddConnectorState;
    configurationSelection: PortableConnectorConfigurationSelection;
    navigate: (href: ResolvedPathname, options?: { invalidateAll: true; replaceState: true }) => Promise<void>;
  } = $props();

  const state = untrack(() => new PortableConnectorWorkspaceState(data, api, () => (page.shallow?.url ?? page.url).href));
  const descriptionSelection = new PortableCapabilityDescriptionSelection();
  const toast = useToast();
  const heading = $props.id();

  beforeNavigate(({ from, to, cancel }) => {
    if (!from || !to || to.url.pathname !== from.url.pathname ||
      to.url.searchParams.get('connector') !== from.url.searchParams.get('connector')) {
      if (state.configurationWizard?.saving) {
        cancel();
        return;
      }
      state.revision?.closeReview();
      for (const { editor } of state.editors) editor.close();
      configurationSelection.close();
    }
  });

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
    selectedConnectorId: state.configuration?.connector.id,
    configureSelected,
    nativeAvailable: () => state.data.nativeAvailable,
    nativeUnavailable: () => state.data.unavailableKinds.includes('native'),
    disabled: () => false
  }));

  async function select(row: PortableConnectorRow): Promise<void> {
    if (row.id === state.configuration?.connector.id) return;
    state.revision?.closeReview();
    try {
      await navigate(connectorWorkspaceHref(row, state.requestedCapability));
    } catch {
      toast.error('Could not open this portable connector. Try again.');
    }
  }

  function configureSelected(): boolean {
    const connectorId = state.configuration?.connector.id;
    if (!connectorId || state.revision?.busy) return false;
    configurationSelection.open(connectorId);
    return true;
  }

  function configure(): void {
    state.closeActionMenu();
    configureSelected();
  }

  function editCapabilityDescription(connectorId: string): void {
    state.closeActionMenu();
    descriptionSelection.open(connectorId);
  }

  async function deleteConnector(): Promise<void> {
    const href = await state.confirmDeletion();
    if (!href) return;
    try {
      await navigate(href, { invalidateAll: true, replaceState: true });
    } catch {
      toast.error('The connector was deleted, but the workspace could not refresh.');
    }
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
  const exposure = new ToolExposureSelection();
</script>

{#if exposure.editor}
  <ToolExposureEditor {...exposure.editor} close={exposure.close} />
{/if}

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

{#if state.pendingDeletion}
  <ModalShell title={`Delete ${state.pendingDeletion.name}?`} titleId={`${heading}-delete`}
    descriptionId={`${heading}-delete-description`} close={() => { void focusActionMenu(state.cancelDeletion()); }}
    closeDisabled={state.deleting} role="alertdialog" --modal-width="28rem" --modal-overflow="auto">
    <p id={`${heading}-delete-description`} class="deletion-description">This permanently removes the connector and its saved configuration. Its source draft is kept.</p>
    {#if state.deletionError}
      <p class="error" role="alert">{state.deletionError}</p>
    {/if}
    <div class="deletion-actions">
      <Button variant="secondary" data-dialog-cancel disabled={state.deleting}
        onclick={() => { void focusActionMenu(state.cancelDeletion()); }}>Cancel</Button>
      <LoadingButton variant="danger" label="Delete connector" loading={state.deleting} loadingLabel="Deleting connector"
        onclick={deleteConnector} />
    </div>
  </ModalShell>
{/if}

<UnifiedConnectorWorkspace
  kind="portable"
  items={state.items}
  unifiedRows={state.data.unifiedRows}
  unavailableKinds={state.data.unavailableKinds}
  selectedId={state.selectedId}
  detailLabel="Portable connector detail"
  rowForItem={(row: PortableConnectorRow) => row}
  onselect={select}
>
  {#snippet actions(row: PortableConnectorRow)}
    <div class="portable-actions" id={`${heading}-actions-${row.id}`}>
      <AdminSidebarActionMenu open={state.actionMenuConnectorId === row.id} label={`Open actions for ${row.name}`} tooltip="Connector actions"
        onopenchange={(open) => state.setActionMenuOpen(row.id, open)}>
        {#snippet menu()}
          {@const runtime = state.runtime}
          {@const action = runtime?.publicationAction}
          <Button variant="unstyled" type="button" role="menuitem"
            disabled={state.revision?.busy} onclick={configure}>Configure</Button>
          <Button variant="unstyled" type="button" role="menuitem" onclick={() => editCapabilityDescription(row.id)}>Edit capability description</Button>
          <Button variant="unstyled" type="button" role="menuitem"
            onclick={(event: MouseEvent & { currentTarget: HTMLButtonElement }) => { exposure.connector('portable', row.id, row.name, event.currentTarget); state.closeActionMenu(); }}>Default tool exposure</Button>
          {#if runtime && action}
            <LoadingButton variant="unstyled" type="button" role="menuitem" label={action}
              loading={runtime.isSavingPublication()} loadingLabel="Updating publication"
              disabled={runtime.controlsDisabled} onclick={() => state.requestPublication(row, action)} />
          {/if}
          <Button variant="unstyled" class="portable-delete" type="button" role="menuitem" disabled={!state.canDelete}
            onclick={() => state.requestDeletion(row)}>Delete</Button>
        {/snippet}
      </AdminSidebarActionMenu>
    </div>
  {/snippet}
  {#snippet detail()}
    {#if state.selectedId && state.configuration && state.tools && state.runtime}
      {@const connector = state.configuration.connector}
      {@const runtime = state.runtime}
      {@const tools = state.tools}
      <ConnectorDetailSummary headingId={heading} title={connector.name} publicationStatus={runtime.publicationStatus}>
        {#snippet description()}<p>{connector.description}</p>{/snippet}
        {#snippet statusOverview()}
          {@const readiness = runtime.readiness}
          {@const toolCount = tools.count}
          <ConnectorStatusOverview
            spotlight={{
              label: 'Runtime readiness',
              value: readiness ? portableDiagnosticMessage(readiness) : runtime.status === 'loading' ? 'Loading…' : 'Unavailable',
              icon: readiness === 'ready' ? 'check' : readiness ? 'warning' : 'unknown',
              tone: readiness === 'ready' ? 'success' : readiness ? 'warning' : 'neutral'
            }}
            entries={[
              { label: 'Connector type', value: 'Portable', icon: 'source' },
              { label: 'Configuration', value: portableConfigurationStatus(connector.configured), icon: connector.configured ? 'check' : 'unknown' },
              { label: 'Tool inventory', value: toolCount === undefined ? (tools.inventory.status === 'loading' ? 'Loading…' : 'Unavailable') : (toolCount === 1 ? '1 tool' : `${toolCount} tools`), icon: 'tools' }
            ]}
          />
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
        {#if state.revision}
          <PortableConnectorRevisions state={state.revision} connectorName={connector.name} detailHeadingId={heading} />
        {/if}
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
        {#if configurationSelection.connectorId === connector.id && state.configurationWizard}
          <ModalShell title="Configure connector" titleId={`${heading}-configure`}
            close={() => { void closeConfiguration(connector.id); }} closeDisabled={state.configurationWizard.saving} --modal-overflow="auto">
            <PortableConnectorConfiguration wizard={state.configurationWizard} />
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
  .portable-actions :global(.portable-delete[role='menuitem']) { color: var(--admin-danger-text); }
  .error { color: var(--admin-danger); }
  .deletion-description { color: var(--admin-muted); }
  .deletion-actions { display: flex; flex-wrap: wrap; gap: .5rem; justify-content: flex-end; margin-top: 1.5rem; }
</style>
