<script lang="ts">
  import type { ResolvedPathname } from '$app/types';
  import { beforeNavigate } from '$app/navigation';
  import { page } from '$app/state';
  import { onMount, tick, untrack } from 'svelte';
  import { parseConnectorCapability } from '#lib/admin/connector-capabilities.js';
  import type { SdkConnectors } from '#lib/admin/sdk-connectors/port.js';
  import { connectorWorkspaceHref, sdkOrigin, sdkConfigurationStatus, type SdkConnectorRow } from '#lib/admin/unified-connectors.js';
  import { useToast } from '#lib/components/feedback/index.js';
  import ModalShell from '#lib/components/shared/ModalShell.svelte';
  import CapabilityDescriptionOverrideModal from '../capability-descriptions/CapabilityDescriptionOverrideModal.svelte';
  import type { AddConnectorState } from '../connectors/add-connector-state.svelte.js';
  import DeletionModal from '#lib/components/deletion-review/DeletionModal.svelte';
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
  import SdkConnectorConfiguration from './SdkConnectorConfiguration.svelte';
  import PromptCatalog from '../capability-catalogs/PromptCatalog.svelte';
  import ResourceCatalog from '../capability-catalogs/ResourceCatalog.svelte';
  import SdkConnectorTools from './SdkConnectorTools.svelte';
  import SdkConnectorRevisions from './SdkConnectorRevisions.svelte';
  import { SdkCapabilityDescriptionSelection } from './sdk-capability-description-selection.svelte.js';
  import { SdkConnectorWorkspaceState, type SdkConnectorConfigurationSelection, type SdkConnectorWorkspaceData } from './sdk-connector-workspace-state.svelte.js';
  import { sdkDiagnosticMessage } from './sdk-runtime-feedback.js';

  let { data, api, addConnector, configurationSelection, navigate }: {
    data: SdkConnectorWorkspaceData;
    api: SdkConnectors;
    addConnector: AddConnectorState;
    configurationSelection: SdkConnectorConfigurationSelection;
    navigate: (href: ResolvedPathname, options?: { invalidateAll: true; replaceState: true }) => Promise<void>;
  } = $props();

  const state = untrack(() => new SdkConnectorWorkspaceState(data, api, () => (page.shallow?.url ?? page.url).href));
  const descriptionSelection = new SdkCapabilityDescriptionSelection();
  const toast = useToast();
  const heading = $props.id();

  beforeNavigate(({ from, to, cancel }) => {
    const wizard = state.configurationWizard;
    if (wizard?.saving || wizard?.bindings.pending) {
      cancel();
      if (wizard.bindings.pending) void wizard.cancel();
      return;
    }
    if (!from || !to || to.url.pathname !== from.url.pathname ||
      (state.data.revisionPin && to.url.search !== from.url.search) ||
      to.url.searchParams.get('connector') !== from.url.searchParams.get('connector')) {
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
    kind: 'sdk',
    selectedConnectorId: state.configuration?.connector.id,
    items: () => state.items,
    configureSelected: () => state.selectedRow?.configured === false && configureSelected(),
    disabled: () => false
  }));

  async function select(row: SdkConnectorRow): Promise<void> {
    if (state.configurationWizard?.saving || row.id === state.configuration?.connector.id) return;
    state.revision?.closeReview();
    try {
      await navigate(connectorWorkspaceHref(row, state.requestedCapability));
    } catch {
      toast.error('Could not open this SDK connector. Try again.');
    }
  }

  function configureSelected(): boolean {
    const connectorId = state.configuration?.connector.id;
    if (!connectorId || !state.selectedRow?.availableActions.includes('configure') || state.revision?.busy || state.runtime?.isSavingPublication()) return false;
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

  async function refreshAfterDeletion(): Promise<void> {
    const href = state.completeDeletion();
    if (!href) return;
    try {
      await navigate(href, { invalidateAll: true, replaceState: true });
    } catch {
      toast.error('The connector was deleted, but the workspace could not refresh.');
    }
  }

  async function closeConfiguration(connectorId: string): Promise<void> {
    const wizard = state.configurationWizard;
    if (wizard?.saving) return;
    if (wizard?.bindings.pending) await wizard.cancel();
    if (configurationSelection.connectorId !== connectorId) return;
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
  <CapabilityDescriptionOverrideModal kind="sdk" connectorId={descriptionSelection.connectorId}
    close={() => { void focusActionMenu(descriptionSelection.close()); }} />
{/if}

{#if state.pendingPublication}
  {@const pending = state.pendingPublication}
  <PublicationConfirmationModal
    open={true}
    title={`${pending.action} ${pending.connectorName}?`}
    message={`Please confirm that you want to ${pending.action.toLowerCase()} the SDK connector ${pending.connectorName}.`}
    confirmLabel={pending.action}
    onconfirm={() => { void focusActionMenu(state.confirmPublication()); }}
    oncancel={() => { void focusActionMenu(state.cancelPublication()); }}
  />
{/if}

{#if state.pendingDeletion}
  {#key state.pendingDeletion}
    <DeletionModal target={{ connector_kind: 'sdk', connector_id: `sdk:${state.pendingDeletion}` }}
      onclose={() => { void focusActionMenu(state.closeDeletion()); }} ondeleted={refreshAfterDeletion} />
  {/key}
{/if}

<UnifiedConnectorWorkspace
  kind="sdk"
  items={state.items}
  unifiedRows={state.data.unifiedRows}
  unavailableKinds={state.data.unavailableKinds}
  selectedId={state.selectedId}
  detailLabel="SDK connector detail"
  rowForItem={(row: SdkConnectorRow) => row}
  onselect={select}
>
  {#snippet actions(row: SdkConnectorRow)}
    <div class="sdk-actions" id={`${heading}-actions-${row.id}`}>
      <AdminSidebarActionMenu open={state.actionMenuConnectorId === row.id} label={`Open actions for ${row.name}`} tooltip="Connector actions"
        onopenchange={(open: boolean) => state.setActionMenuOpen(row.id, open)}>
        {#snippet menu()}
          {@const runtime = state.runtime}
          {@const action = runtime?.publicationAction}
          {#if row.availableActions.includes('configure')}
            <Button variant="unstyled" type="button" role="menuitem"
              disabled={state.revision?.busy || runtime?.isSavingPublication()} onclick={configure}>Configure</Button>
          {/if}
          <Button variant="unstyled" type="button" role="menuitem" onclick={() => editCapabilityDescription(row.id)}>Edit capability description</Button>
          {#if runtime && action}
            <LoadingButton variant="unstyled" type="button" role="menuitem" label={action}
              loading={runtime.isSavingPublication()} loadingLabel="Updating publication"
              disabled={runtime.controlsDisabled} onclick={() => state.requestPublication(row, action)} />
          {/if}
          {#if !row.installation}
            <Button variant="unstyled" class="sdk-delete" type="button" role="menuitem" disabled={!state.canDelete}
              onclick={() => state.requestDeletion(row)}>Delete</Button>
          {/if}
        {/snippet}
      </AdminSidebarActionMenu>
    </div>
  {/snippet}
  {#snippet detail()}
    {#if state.selectedId && state.selectedRow && state.tools && state.runtime}
      {@const connector = state.selectedRow}
      {@const runtime = state.runtime}
      {@const tools = state.tools}
      {@const reads = runtime.reads}
      {@const available = tools.inventory.status === 'available'}
      {@const prompts = available ? reads.prompts.length : undefined}
      {@const resources = available ? reads.resources.resources.length : undefined}
      <ConnectorDetailSummary headingId={heading} title={connector.name} iconDataUrl={connector.iconDataUrl} publicationStatus={runtime.accessLost ? undefined : connector.status}>
        {#snippet description()}
          <p>{connector.description}</p>
          <p class={['installation', { error: connector.installation?.delivery_status === 'failed' }]}>{sdkOrigin(connector.installation)}</p>
        {/snippet}
        {#snippet statusOverview()}
          {@const readiness = runtime.readiness}
          {@const count = available ? (tools.count ?? 0) + (prompts ?? 0) + (resources ?? 0) : undefined}
          <ConnectorStatusOverview
            spotlight={{
              label: 'Runtime readiness',
              value: readiness ? sdkDiagnosticMessage(readiness) : runtime.status === 'loading' ? 'Loading…' : 'Unavailable',
              icon: readiness === 'ready' ? 'check' : readiness ? 'warning' : 'unknown',
              tone: readiness === 'ready' ? 'success' : readiness ? 'warning' : 'neutral'
            }}
            entries={[
              { label: 'Connector type', value: 'SDK', icon: 'source' },
              { label: 'Configuration', value: sdkConfigurationStatus(connector.configured), icon: connector.configured ? 'check' : 'unknown' },
              { label: 'Capabilities', value: count === undefined ? (tools.inventory.status === 'loading' ? 'Loading…' : 'Unavailable') : String(count), icon: 'tools' }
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
              <Button variant="secondary" size="compact" onclick={state.reloadRuntime}>Reload runtime</Button>
            </div>
          {/if}
        {/snippet}
        {#snippet technicalDetails()}
          <ConnectorReferenceGroup title="Identity">
            <ConnectorDetailItem label="Connector ID" variant="detail"><CopyableValue value={connector.id} inlineLabel="connector ID" /></ConnectorDetailItem>
          </ConnectorReferenceGroup>
        {/snippet}
        {#if state.revision}
          <SdkConnectorRevisions state={state.revision} connectorName={connector.name} detailHeadingId={heading} />
        {/if}
        <ConnectorCapabilities selected={parseConnectorCapability(state.requestedCapability)}
          counts={{ tools: tools.count, prompts, resources }} currentUrl={new URL((page.shallow?.url ?? page.url).href)}>
          {#snippet children(activeCapability)}
            {#if activeCapability === 'tools'}
              <SdkConnectorTools state={tools} {runtime} />
            {:else if !available}
              {#if tools.inventory.status === 'loading'}
                <p role="status">Loading {activeCapability}…</p>
              {:else}
                <p role="alert">Could not load {activeCapability}.</p>
                <Button variant="secondary" onclick={tools.load}>Reload capabilities</Button>
              {/if}
            {:else}
              {@const section = activeCapability === 'prompts' ? 'prompts' : 'resources'}
              {@const dirty = reads.changes(section).length > 0}
              {@const editable = runtime.canEditReads && (section === 'prompts' ? prompts : resources)}
              {#snippet save()}
                <Button disabled={!dirty || runtime.controlsDisabled} onclick={() => runtime.saveReads(section)}>Save {section}</Button>
              {/snippet}
              {#if section === 'prompts'}
                <PromptCatalog embedded catalog={{ prompts: reads.prompts }} {dirty} pending={runtime.controlsDisabled}
                  activationEnabled={editable ? (name: string) => reads.enabled(name, 'prompt') : undefined}
                  onActivationChange={editable ? (name: string, enabled: boolean) => reads.set(name, 'prompt', enabled) : undefined}>
                  {@render save()}
                </PromptCatalog>
              {:else}
                <ResourceCatalog embedded catalog={reads.resources} {dirty} pending={runtime.controlsDisabled}
                  activationEnabled={editable ? reads.enabled : undefined}
                  onActivationChange={editable ? reads.set : undefined}>
                  {@render save()}
                </ResourceCatalog>
              {/if}
            {/if}
          {/snippet}
        </ConnectorCapabilities>
        {#if configurationSelection.connectorId === connector.id && state.configurationWizard}
          <ModalShell title="Configure connector" titleId={`${heading}-configure`}
            close={() => { void closeConfiguration(connector.id); }} closeDisabled={state.configurationWizard.saving} --modal-overflow="auto">
            <SdkConnectorConfiguration wizard={state.configurationWizard} />
          </ModalShell>
        {/if}
      </ConnectorDetailSummary>
    {:else}
      <p class="empty">No SDK connector selected.</p>
    {/if}
  {/snippet}
</UnifiedConnectorWorkspace>

<style>
  .installation { overflow-wrap: anywhere; }
  .empty { color: var(--admin-muted); }
  .runtime-feedback { align-items: center; color: var(--admin-muted); display: flex; flex-wrap: wrap; font-size: .8125rem; gap: .75rem; margin-top: .75rem; }
  .sdk-actions :global(.sdk-delete[role='menuitem']) { color: var(--admin-danger-text); }
  .error { color: var(--admin-danger); }
</style>
