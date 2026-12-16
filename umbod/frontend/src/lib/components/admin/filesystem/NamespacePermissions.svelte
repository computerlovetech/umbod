<script lang="ts">
  import AdminPermissionList from '../shared/AdminPermissionList.svelte';
  import AdminPermissionRow from '../shared/AdminPermissionRow.svelte';
  import AdminSaveAction from '../shared/AdminSaveAction.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import DelayedSpinner from '#lib/components/primitives/loading/DelayedSpinner.svelte';
  import SegmentedRadio from '../../shared/SegmentedRadio.svelte';
  import NamespaceIcon from './NamespaceIcon.svelte';
  import type { NamespaceManagementState } from './namespace-management-state.svelte';

  let { state }: { state: NamespaceManagementState } = $props();
  const id = $props.id();
  const showEmpty = $derived(state.namespaces.length === 0 && !state.busy && !state.error && !state.needsReload);
</script>

<section class="namespaces" aria-labelledby={id + '-title'}>
  <h3 id={id + '-title'}>Shared namespaces</h3>
  <DelayedSpinner active={state.busy} label="Updating namespaces" />
  {#if state.error || state.needsReload}
    <div>
      {#if state.error}<p role="alert">{state.error}</p>{/if}
      <Button variant="secondary" disabled={!state.canOpenEditor} onclick={state.requestReload}>Reload namespaces</Button>
    </div>
  {/if}
  {#if state.selectedGroupId === null}<p class="empty">Select a group to assign access.</p>{/if}
  {#if state.namespaces.length > 0 || showEmpty}
    <AdminPermissionList label="Shared namespaces" identityHeading="Namespace" busy={state.busy} emptyMessage={showEmpty ? 'No shared namespaces' : undefined}>
      {#each state.namespaces as namespace (namespace.id)}
        {#snippet access()}
          <SegmentedRadio size="compact" accessibleName={'Access to ' + namespace.name} options={state.accessOptions} value={state.access(namespace.id)} disabled={!state.canAssignAccess} onchange={(access) => state.stageAccess(namespace.id, access)} />
        {/snippet}
        <AdminPermissionRow name={namespace.name} description={namespace.description} access={state.selectedGroupId !== null ? access : undefined}>
          {#snippet icon()}<NamespaceIcon />{/snippet}
        </AdminPermissionRow>
      {/each}
    </AdminPermissionList>
  {/if}
  {#if state.reloadConfirmation}
    <div class="reload-warning" role="alert">
      <p>You have unsaved permission changes. Discard them or cancel before reloading namespaces.</p>
      <Button variant="danger" onclick={() => state.resolveReload('discard')}>Discard changes</Button>
      <Button variant="secondary" onclick={() => state.resolveReload('cancel')}>Cancel</Button>
    </div>
  {/if}
  {#if state.permissionError}<p role="alert">{state.permissionError}</p>{/if}
</section>

<form class="permission-save" onsubmit={(event) => { event.preventDefault(); void state.savePermissions(); }}>
  <AdminSaveAction label="Save permissions" loadingLabel="Saving permissions..." loading={state.savingPermissions} disabled={!state.canSavePermissions} message={state.permissionFeedback.message} tone={state.permissionFeedback.tone} icon={state.permissionFeedback.icon} />
</form>

<style>
  .namespaces { display: grid; gap: 1rem; }
  h3 { font-size: 0.9375rem; margin: 0; }
  .reload-warning { background: var(--admin-warning-bg); border: 1px solid var(--admin-warning-border); border-radius: var(--admin-radius); color: var(--admin-warning-text); padding: 1rem; }
  .empty { color: var(--admin-muted); font-size: 0.875rem; margin: 0; }
  p[role='alert'] { color: var(--admin-danger-text); }
</style>
