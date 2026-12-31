<script lang="ts">
  import AdminPermissionList from '../shared/AdminPermissionList.svelte';
  import AdminPermissionRow from '../shared/AdminPermissionRow.svelte';
  import AdminSaveAction from '../shared/AdminSaveAction.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import DelayedSpinner from '#lib/components/primitives/loading/DelayedSpinner.svelte';
  import SegmentedRadio from '../../shared/SegmentedRadio.svelte';
  import NamespaceIcon from './NamespaceIcon.svelte';
  import AdminToggle from '../shared/AdminToggle.svelte';
  import type { ComponentProps } from 'svelte';
  import { accessLabels, type NamespaceAccessRow } from './namespace-access.js';

  type Editor = Readonly<{
    namespaces: readonly NamespaceAccessRow[];
    busy: boolean;
    error: string;
    canAssignAccess: boolean;
    canSavePermissions: boolean;
    savingPermissions: boolean;
    permissionFeedback: Pick<ComponentProps<typeof AdminSaveAction>, 'message' | 'tone' | 'icon'>;
    stageAccess(id: string, value: string): void;
    savePermissions(): Promise<void>;
  }>;

  type GroupEditor = Editor & Readonly<{
    writePolicy: 'patch';
    canOpenEditor: boolean;
    needsReload: boolean;
    reloadConfirmation: boolean;
    permissionError: string;
    requestReload: () => void;
    resolveReload(decision: 'cancel' | 'discard'): void;
  }>;

  type ReplacementEditor = Editor & Readonly<{
    writePolicy: 'replace';
    requiresOptIn: boolean;
    enabled: boolean;
    nodeSharesEnabled: boolean;
    nodeShareControl: boolean;
    editable: boolean;
    ready: boolean;
    hasUnsavedChanges: boolean;
    setEnabled: (enabled: boolean) => void;
    setNodeSharesEnabled: (enabled: boolean) => void;
    reload: () => Promise<void>;
    discard: () => void;
  }>;

  let { state }: { state: GroupEditor | ReplacementEditor } = $props();
  const group = $derived(state.writePolicy === 'patch' ? state : null);
  const replacement = $derived(state.writePolicy === 'replace' && state.ready ? state : null);
  const options = [{ value: 'none', label: 'No access' }, { value: 'read', label: accessLabels.read }, { value: 'read_write', label: accessLabels.read_write }];
  const filesystemAccess = 'Filesystem includes a private home and full access to files this account owns. Namespace write access includes file deletion.';
  const id = $props.id();
  const accessHeading = $derived(replacement ? 'Direct access' : 'Access');
  const showEmpty = $derived(state.namespaces.length === 0 && !state.busy && !state.error && !group?.needsReload);
</script>

{#snippet activation(editor: ReplacementEditor, label: string, checked: boolean, update: (enabled: boolean) => void, descriptionId: string, description: string)}
  <div>
    <div class="gate">
      <strong>{label}</strong>
      {#if editor.editable}
        <AdminToggle {checked} ariaLabel={label} ariaDescribedBy={descriptionId}
          disabled={!editor.canAssignAccess} onchange={(event: Event): void => {
            if (event.currentTarget instanceof HTMLInputElement) update(event.currentTarget.checked);
          }} />
      {:else}
        <span>{checked ? 'Enabled' : 'Disabled'} · Read-only</span>
      {/if}
    </div>
    <div class="summary" id={descriptionId}>{description}</div>
  </div>
{/snippet}

<section class="namespaces" aria-labelledby={id + '-title'}>
  <h3 id={id + '-title'}>Shared namespaces</h3>
  <DelayedSpinner active={state.busy} label="Updating namespaces" />
  {#if state.error || group?.needsReload}
    <div>
      {#if state.error}<p role="alert">{state.error}</p>{/if}
      {#if state.writePolicy === 'replace'}
        <Button variant="secondary" disabled={state.busy} onclick={state.reload}>{state.hasUnsavedChanges ? 'Discard and reload' : 'Reload namespaces'}</Button>
      {:else}
        <Button variant="secondary" disabled={!state.canOpenEditor} onclick={state.requestReload}>Reload namespaces</Button>
      {/if}
    </div>
  {/if}
  {#if replacement}
    {#if replacement.requiresOptIn}
      {@render activation(replacement, 'Enable Filesystem', replacement.enabled, replacement.setEnabled, id + '-filesystem', filesystemAccess)}
      {#if !replacement.enabled}
        <p class="summary">Previous opt-ins no longer apply after the upgrade. Review existing grants before re-enabling Filesystem{replacement.nodeShareControl ? ' or item shares' : ''}.</p>
      {/if}
    {:else}
      <p class="summary">{filesystemAccess}</p>
    {/if}
    {#if replacement.nodeShareControl}
      {@render activation(replacement, 'Allow file and folder shares', replacement.nodeSharesEnabled,
        replacement.setNodeSharesEnabled, id + '-shares',
        'Direct shares and existing group shares can allow deletion and sharing with others. They take effect only when Filesystem is enabled.')}
    {/if}
  {/if}
  {#if state.namespaces.length > 0 || showEmpty}
    <AdminPermissionList label="Shared namespaces" identityHeading="Namespace" {accessHeading} busy={state.busy} emptyMessage={showEmpty ? 'No shared namespaces' : undefined}>
      {#each state.namespaces as namespace (namespace.id)}
        {#snippet access()}
          {#if replacement && !replacement.editable}
            Direct: {accessLabels[namespace.direct]}
          {:else}
            <SegmentedRadio size="compact" accessibleName={accessHeading + ' to ' + namespace.name}
              {options} value={namespace.direct}
              disabled={!state.canAssignAccess} onchange={(access: string): void => state.stageAccess(namespace.id, access)} />
          {/if}
        {/snippet}
        <AdminPermissionRow name={namespace.name} description={namespace.description} {accessHeading} {access}>
          {#snippet icon()}<NamespaceIcon />{/snippet}
          {#snippet summary()}
            {#if namespace.evidence}
              <div class="summary" aria-live="polite">
                <strong>Effective: {namespace.evidence.effective}</strong>
                {#if namespace.evidence.inherited}<div>Inherited · {namespace.evidence.inherited}</div>{/if}
              </div>
            {/if}
          {/snippet}
        </AdminPermissionRow>
      {/each}
    </AdminPermissionList>
  {/if}
  {#if group?.reloadConfirmation}
    <div class="reload-warning" role="alert">
      <p>You have unsaved permission changes. Discard them or cancel before reloading namespaces.</p>
      <Button variant="danger" onclick={() => group?.resolveReload('discard')}>Discard changes</Button>
      <Button variant="secondary" onclick={() => group?.resolveReload('cancel')}>Cancel</Button>
    </div>
  {/if}
  {#if group?.permissionError}<p role="alert">{group.permissionError}</p>{/if}
</section>

{#if group || replacement?.editable}
  <form class="permission-save" onsubmit={(event) => { event.preventDefault(); void state.savePermissions(); }}>
    {#if replacement?.hasUnsavedChanges}
      <Button type="button" variant="quiet" disabled={replacement.busy} onclick={replacement.discard}>Discard</Button>
    {/if}
    <AdminSaveAction label="Save permissions" loadingLabel="Saving permissions..." loading={state.savingPermissions}
      disabled={!state.canSavePermissions} {...state.permissionFeedback} />
  </form>
{/if}

<style>
  .gate { display: flex; justify-content: space-between; align-items: center; gap: 0.5rem; flex-wrap: wrap; font-size: 0.875rem; }
  .summary { color: var(--admin-muted); font-size: 0.8125rem; margin-top: 0.35rem; }
  .summary strong { color: var(--admin-ink); }
  .namespaces { display: grid; gap: 1rem; }
  h3 { font-size: 0.9375rem; margin: 0; }
  .reload-warning { background: var(--admin-warning-bg); border: 1px solid var(--admin-warning-border); border-radius: var(--admin-radius); color: var(--admin-warning-text); padding: 1rem; }
  p[role='alert'] { color: var(--admin-danger-text); }
</style>
