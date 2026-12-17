<script lang="ts">
  import ConnectorPermissionList from './ConnectorPermissionList.svelte';
  import AdminSaveAction from '#lib/components/admin/shared/AdminSaveAction.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import DelayedSpinner from '#lib/components/primitives/loading/DelayedSpinner.svelte';
  import type { GroupPermissionsState } from './group-permissions-state.svelte';

  let { state }: { state: GroupPermissionsState } = $props();
  const id = $props.id();
  const saveFeedback = (): { message: string; tone: 'success' | 'warning' | 'error' | 'muted' | 'saving'; icon: string } => {
    if (state.saving) return { message: 'Saving changes…', tone: 'saving', icon: '' };
    if (state.saveMessage) return { message: state.saveMessage, tone: 'error', icon: '!' };
    if (state.hasUnsavedChanges) return { message: 'Unsaved changes', tone: 'warning', icon: '•' };
    return { message: 'All changes saved', tone: 'muted', icon: '✓' };
  };
</script>

      {#if state.editorStatus === 'loading'}
        <DelayedSpinner active label="Loading group permissions" />
      {:else if state.editorStatus === 'failed'}
        <div class="group-permissions__warning-panel" role="alert">
          <p>{state.editorError ?? 'Permission data could not be loaded'}</p>
          <Button onclick={state.retrySelection}>Retry</Button>
        </div>
      {:else if state.editorStatus === 'ready' && state.selectedGroupId !== null && state.selectedPermissionSet !== null}
        {#if state.unsavedChangesWarning !== null}
          <div class="group-permissions__warning-panel" role="alert">
            <p>{state.unsavedChangesWarning}</p>
            <Button variant="danger" onclick={() => state.resolveUnsavedChanges('discard')}>Discard changes</Button>
            <Button variant="secondary" onclick={() => state.resolveUnsavedChanges('cancel')}>Cancel</Button>
          </div>
        {/if}

        {#if state.unavailableGrantedConnectors.length > 0}
          <section class="permission-block" aria-labelledby="unavailable-connector-grants-heading">
            <h3 id="unavailable-connector-grants-heading">Unavailable connectors</h3>
            <p>Removals apply after Save permissions.</p>
            <ul class="group-permissions__unavailable-grants">
              {#each state.unavailableGrantedConnectors as connector (connector.id)}
                <li>
                  <span class="group-permissions__connector-name">
                    {connector.displayName}
                    <span>{connector.id}</span>
                  </span>
                  <span class="group-permissions__tag group-permissions__tag-muted">{connector.status}</span>
                  <Button variant="secondary" aria-label={`Remove saved grants for ${connector.displayName}`} disabled={state.saving} onclick={() => state.removeUnavailableConnectorGrants(connector.id)}>Remove saved grants</Button>
                </li>
              {/each}
            </ul>
          </section>
        {/if}

        <section class="connector-permissions" aria-labelledby={id + '-title'}>
          <div class="summary">
            <h3 id={id + '-title'}>Connectors</h3>
            {#if state.connectors.length}
              <span class="group-permissions__tag group-permissions__tag-green">{state.connectors.filter((item) => state.connectorIsGranted(item.id)).length} of {state.connectors.length} granted</span>
            {/if}
          </div>
          <ConnectorPermissionList {state} />
        </section>

        {#if state.saveMessage}
          <div role="alert" class="group-permissions__warning-panel">{state.saveMessage}</div>
        {/if}
        {@const currentSaveFeedback = saveFeedback()}
        <form class="permission-save" onsubmit={(event) => { event.preventDefault(); void state.save(); }}>
          {#if state.hasUnsavedChanges}
            <Button type="button" variant="quiet" disabled={state.saving} onclick={state.discardSelectedDraft}>Discard</Button>
          {/if}
          <AdminSaveAction
            label="Save permissions"
            loadingLabel="Saving permissions..."
            loading={state.saving}
            disabled={!state.canSave}
            message={currentSaveFeedback.message}
            tone={currentSaveFeedback.tone}
            icon={currentSaveFeedback.icon}
          />
        </form>
      {:else}
        <p>Select a group to edit permissions.</p>
      {/if}



<style>
  .connector-permissions { display: grid; grid-template-columns: minmax(0, 1fr); gap: 1rem; }
  .connector-permissions h3 { font-size: 0.9375rem; margin: 0; }
  .summary, .permission-save { display: flex; align-items: center; flex-wrap: wrap; gap: .75rem; }
  .summary { justify-content: space-between; }
  .permission-save { justify-content: flex-end; margin-top: 1.5rem; }

  .group-permissions__connector-name {
    overflow-wrap: anywhere;
    flex: 1 1 12rem;
    font-weight: 600;
    min-width: 0;
  }

  .group-permissions__connector-name span {
    color: var(--admin-muted);
    display: block;
    font-size: 12px;
    line-height: 1.5;
    font-weight: 400;
    margin-top: 2px;
  }

  .group-permissions__tag {
    align-items: center;
    border-radius: 4px;
    display: inline-flex;
    font-size: 11px;
    font-weight: 600;
    gap: 3px;
    padding: 2px 7px;
    white-space: nowrap;
  }

  .group-permissions__tag-muted {
    background: var(--admin-soft);
    border: 1px solid var(--admin-border);
    color: var(--admin-muted);
  }

  .group-permissions__tag-green {
    background: var(--admin-success-bg);
    border: 1px solid var(--admin-success-border);
    color: var(--admin-success-text);
  }

  .group-permissions__unavailable-grants {
    list-style: none;
    margin: 0;
    padding: 0;
  }

  .group-permissions__unavailable-grants li {
    align-items: center;
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    justify-content: space-between;
    padding: 10px 0;
  }

  .group-permissions__warning-panel {
    background: var(--admin-warning-bg);
    border: 1px solid var(--admin-warning-border);
    border-radius: var(--admin-radius);
    color: var(--admin-warning-text);
    font-size: 14px;
    margin: 12px 0;
    line-height: 1.6;
    padding: 14px 16px;
  }

  .group-permissions__warning-panel p {
    margin: 0 0 12px;
  }

</style>
