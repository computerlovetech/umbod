<script lang="ts">
  import Checkbox from '#lib/components/shared/Checkbox.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import ModalShell from '#lib/components/shared/ModalShell.svelte';
  import Form from '#lib/components/admin/shared/Form.svelte';
  import LoadingButton from '#lib/components/primitives/buttons/LoadingButton.svelte';
  import Select from '#lib/components/primitives/selection/Select.svelte';
  import { recipientKey } from '#lib/files/domain/sharing.js';
  import type { SharingDialogState } from '#lib/files/state/sharing-dialog-state.svelte.js';

  let { state, signIn, onSaved }: { state: SharingDialogState; signIn: () => void; onSaved?: (message: string) => void } = $props();
  const id = $props.id();

  async function submit(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    const message = await state.save();
    if (message) onSaved?.(message);
  }
</script>

  {#snippet fields()}
    {#if state.phase === 'loading'}
      <p role="status">Loading sharing…</p>
    {:else if state.phase === 'ready' || state.refreshing}
      {#if state.showInheritance}
        <fieldset class="inheritance">
          <legend class="visually-hidden">Folder permissions</legend>
          <Checkbox id={id + '-inherit'} label="Use the same access as the parent folder" checked={state.inheritance === 'inherit'}
            disabled={!state.canChangeInheritance} inline onchange={(event: Event & { currentTarget: HTMLInputElement }) => state.changeInheritance(event.currentTarget.checked)} />
          <p>{state.inheritance === 'inherit' ? 'People with access to the parent folder also have access here.' : 'Manage access to this folder separately. Existing shares are kept.'}</p>
          <p>Owners stay the same. Subfolders managed separately keep their own access settings.</p>
          {#if state.restoring}
            <Checkbox id={id + '-confirm'} label="I understand that more people may be able to view, edit or delete files in this folder."
              checked={state.restoreConfirmed} disabled={!state.canChangeInheritance} onchange={(event: Event & { currentTarget: HTMLInputElement }) => state.confirmRestore(event.currentTarget.checked)} />
          {/if}
        </fieldset>
      {/if}
      <fieldset class="recipient-types" disabled={state.pending || state.confirmingSwitch || state.refreshing || state.changingInheritance}>
        <legend>Share with</legend>
        <Button type="button" variant={state.recipientType === 'group' ? 'primary' : 'secondary'} aria-pressed={state.recipientType === 'group'} onclick={() => { void state.selectRecipientType('group'); }}>Groups</Button>
        <Button type="button" variant={state.recipientType === 'user' ? 'primary' : 'secondary'} aria-pressed={state.recipientType === 'user'} onclick={() => { void state.selectRecipientType('user'); }}>Users</Button>
        {#if state.showManaged}
          <Button type="button" variant={state.recipientType === 'managed' ? 'primary' : 'secondary'} aria-pressed={state.recipientType === 'managed'} onclick={() => { void state.selectRecipientType('managed'); }}>{state.managedLabel}</Button>
        {/if}
      </fieldset>
      {#if state.confirmingSwitch}
        <div class="switch-confirmation" role="group" aria-label="Unsaved sharing changes">
          <p>Discard unsaved changes?</p>
          <Button variant="secondary" type="button" onclick={state.keepEditing}>Keep editing</Button>
          <Button variant="danger" type="button" onclick={() => { void state.discardAndSwitch(); }}>Discard changes</Button>
        </div>
      {/if}
      <fieldset disabled={!state.editable} aria-busy={state.refreshing}>
        <legend class="visually-hidden">Recipient access</legend>
        <div class="recipient-picker">
          <Select
            id={id + '-recipient'}
            label={state.pickerLabel}
            value=""
            options={state.recipientOptions}
            disabled={!state.editable}
            search={{ value: state.filter, oninput: state.changeFilter, placeholder: state.searchPlaceholder }}
            emptyMessage={state.search.emptyMessage}
            onchange={state.add}
          />
          <p class="search-status" role="status">{state.refreshing ? 'Loading sharing…' : state.search.loading ? 'Searching…' : state.search.hasMore ? 'Refine search for more matches.' : ''}</p>
          {#if state.search.error}<p class="error" role="alert">{state.search.error}</p>{#if !state.search.unavailable}<Button type="button" variant="secondary" disabled={!state.editable} onclick={() => { void state.search.refresh(); }}>Retry search</Button>{/if}{/if}
        </div>
        {#if state.recipientType === 'managed'}
          <p class="search-status">An administrator must enable file and folder shares for each recipient.</p>
          <p class="search-status">Removing a share doesn’t revoke access through groups, folders or namespaces.</p>
        {:else if state.inheritance !== 'independent'}<p class="search-status">People you remove may still have access through a parent folder or the namespace.</p>{/if}
        {#each state.recipients as entry (recipientKey(entry.recipient))}
          {@const name = entry.recipient.type === 'managed' ? `${entry.label} (${entry.id})` : entry.label}
          <section class="recipient" aria-label={name}>
            <div class="recipient-heading"><div><h3>{entry.label}</h3>{#if entry.label !== entry.id}<p class="provider-id">{entry.id}</p>{/if}</div><Button variant="quiet" size="compact" type="button" aria-label={`Remove ${name}`} onclick={() => state.remove(entry.id)}>Remove</Button></div>
            <div class="permissions">
              {#each state.permissions as permission (permission.value)}
                <label class="permission"><input type="checkbox" checked={entry.permissions.includes(permission.value)} onchange={(event) => state.changePermission(entry.id, permission.value, event.currentTarget.checked)} />{permission.label}</label>
              {/each}
            </div>
            {#if state.folder}<label class="permission scope"><input type="checkbox" checked={entry.recursive} onchange={(event) => state.changeRecursive(entry.id, event.currentTarget.checked)} />Include contents</label>{/if}
            {#if entry.permissions.length === 0}<p class="error" role="alert">Choose at least one permission or remove this recipient.</p>{/if}
          </section>
        {/each}
      </fieldset>
    {/if}
    {#if state.wideningContents}<p class="scope-warning" role="alert">Saving will extend this sharing to existing and future contents.</p>{/if}
    {#if state.error}<p class="error" role="alert">{state.error}</p>{/if}
    {#if state.needsReload || state.phase === 'error'}<LoadingButton label="Reload latest access" loading={false} variant="secondary" disabled={state.pending} onclick={state.reloadLatest} />{/if}
    {#if state.phase === 'sign-in'}<LoadingButton label="Sign in" loading={false} variant="secondary" onclick={signIn} />{/if}
  {/snippet}
  {#snippet actions()}
    <LoadingButton label="Cancel" loading={false} disabled={state.pending} variant="secondary" data-dialog-cancel onclick={() => { void state.close(); }} />
    <LoadingButton type="submit" label={state.saveLabel} loadingLabel="Saving…" loading={state.pending} disabled={!state.canSave} />
  {/snippet}
<ModalShell title={`Share “${state.nodeName}”`} titleId={id + '-title'} close={() => { void state.close(); }} closeDisabled={state.pending} initialFocus='button[aria-label="Close"]' --modal-width="42rem" --modal-padding="1.25rem">
  <Form aria-label="Manage sharing" onsubmit={submit} {fields} {actions} />
</ModalShell>

<style>
  h3 { font-size: 0.95rem; margin: 0; overflow-wrap: anywhere; }
  p { margin: 0; line-height: 1.5; }
  .provider-id { font-size: 0.85rem; color: var(--admin-muted); }
  fieldset { display: grid; gap: 1rem; min-width: 0; border: 0; margin: 0; padding: 0; }
  .inheritance { gap: 0.5rem; margin-bottom: 1rem; padding-bottom: 1rem; border-bottom: 1px solid var(--admin-border); }
  .inheritance p { color: var(--admin-muted); font-size: 0.85rem; }
  .recipient-picker { display: grid; gap: 0.5rem; }
  .search-status { min-block-size: 1.5em; font-size: 0.85rem; color: var(--admin-muted); }
  .recipient { min-width: 0; padding: 1rem; border: 1px solid var(--admin-border); border-radius: var(--admin-radius); }
  .recipient-heading { display: flex; align-items: start; justify-content: space-between; gap: 0.75rem; }
  .recipient-heading > div { min-width: 0; }
  .provider-id { white-space: pre-wrap; overflow-wrap: anywhere; }
  .permissions { display: flex; flex-wrap: wrap; gap: 0.75rem 1rem; margin-top: 0.85rem; }
  .scope { margin-top: 0.85rem; }
  .scope-warning { margin-top: 0.75rem; }
  .permission { display: inline-flex; align-items: center; gap: 0.4rem; font-size: 0.85rem; }
  input[type='checkbox'] { accent-color: var(--admin-accent); width: 1rem; height: 1rem; }
  .error { padding: 0.65rem; border-radius: var(--admin-radius); background: var(--admin-danger-bg); color: var(--admin-danger-text); font-size: 0.85rem; }
  :focus-visible { outline: 2px solid var(--admin-accent); outline-offset: 3px; }
  .visually-hidden { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  .recipient-types { display: flex; flex-wrap: wrap; gap: 0.5rem; margin-bottom: 1rem; }
  .recipient-types legend { font-size: 0.8125rem; font-weight: 600; margin-bottom: 0.35rem; }
  .switch-confirmation { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem; margin-bottom: 1rem; }
  @media (max-width: 480px) { .recipient { padding: 0.75rem; } }
</style>
