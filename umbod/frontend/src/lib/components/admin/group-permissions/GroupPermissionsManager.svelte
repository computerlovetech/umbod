<script lang="ts">
  import { saveFeedback } from './permission-presentation.js';
  import { capabilityPermissionId } from '#lib/admin/group-permissions.js';
  import ConnectorPermissionList from './ConnectorPermissionList.svelte';
  import AdminSaveAction from '#lib/components/admin/shared/AdminSaveAction.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import DelayedSpinner from '#lib/components/primitives/loading/DelayedSpinner.svelte';
  import type { ConnectorEditor } from './connector-editor.svelte';

  let { state }: { state: ConnectorEditor } = $props();
  const id = $props.id();
</script>

      {#if state.editorStatus === 'loading'}
        <DelayedSpinner active label="Loading permissions" />
      {:else if state.editorStatus === 'failed'}
        <div class="group-permissions__warning-panel" role="alert">
          <p>{state.editorError ?? 'Permission data could not be loaded'}</p>
          {#if !state.group?.stale}<Button onclick={state.retrySelection}>Retry</Button>{/if}
        </div>
      {:else if state.editorStatus === 'ready'}
        {@const group = state.group}

        {#if !group && state.orphans.length}
          <section class="permission-block">
            <h3>Unavailable direct grants</h3>
            {#each state.orphans as grant (capabilityPermissionId(grant))}
              <p><code>{grant.connectorId} · {grant.kind}: {grant.key}</code>
                <Button variant="secondary" disabled={state.saving || state.conflict} onclick={() => state.setCapabilityPermissions(grant.connectorId, [grant], false)}>Remove</Button>
              </p>
            {/each}
          </section>
        {/if}
        {#if group && group.unavailableGrantedConnectors.length > 0}
          <section class="permission-block" aria-labelledby="unavailable-connector-grants-heading">
            <h3 id="unavailable-connector-grants-heading">Unavailable connectors</h3>
            <p>Removals apply after Save permissions.</p>
            <ul class="group-permissions__unavailable-grants">
              {#each group.unavailableGrantedConnectors as connector (connector.id)}
                <li>
                  <span class="group-permissions__connector-name">
                    {connector.displayName}
                    <span>{connector.id}</span>
                  </span>
                  <span class="group-permissions__tag group-permissions__tag-muted">{connector.status}</span>
                  <Button variant="secondary" aria-label={`Remove saved grants for ${connector.displayName}`} disabled={state.saving} onclick={() => group.removeUnavailableConnectorGrants(connector.id)}>Remove saved grants</Button>
                </li>
              {/each}
            </ul>
          </section>
        {/if}

        <section class="connector-permissions" aria-labelledby={id + '-title'}>
          <div class="summary">
            <h3 id={id + '-title'}>Connectors</h3>
            {#if state.connectors.length}
              <span class="group-permissions__tag group-permissions__tag-green">{state.connectors.filter((item) => state.connectorIsGranted(item.id)).length} of {state.connectors.length} {group ? 'granted' : 'effective'}</span>
            {/if}
          </div>
          <ConnectorPermissionList {state} />
        </section>

        {#if state.saveMessage}
          <div role="alert" class="group-permissions__warning-panel">
            {state.saveMessage}
            {#if state.conflict}<Button variant="secondary" onclick={state.retrySelection}>Reload permissions</Button>{/if}
          </div>
        {/if}
        <form class="permission-save" onsubmit={(event) => { event.preventDefault(); void state.save(); }}>
          {#if state.hasUnsavedChanges}
            <Button type="button" variant="quiet" disabled={state.saving} onclick={state.discardSelectedDraft}>Discard</Button>
          {/if}
          <AdminSaveAction
            label="Save permissions"
            loadingLabel="Saving permissions..."
            loading={state.saving}
            disabled={!state.canSave}
            {...saveFeedback(state.saving, state.hasUnsavedChanges, state.saveMessage)}
          />
        </form>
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
