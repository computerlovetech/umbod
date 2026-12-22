<script lang="ts">
  import { onDestroy, tick, untrack, type Snippet } from 'svelte';
  import type { IdentityGroupDirectory } from '#lib/identity-directory/port.js';
  import DeletionModal from '#lib/components/deletion-review/DeletionModal.svelte';
  import ModalShell from '#lib/components/shared/ModalShell.svelte';
  import PlusIcon from '#lib/components/shared/PlusIcon.svelte';
  import AdminRecordList from '../shared/AdminRecordList.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import Select from '#lib/components/primitives/selection/Select.svelte';
  import type { ProviderGroupMappingsState } from './provider-group-mappings-state.svelte';
  import { ProviderGroupSuggestions } from './provider-group-suggestions.svelte';

  let { state, groupDirectory, header }: {
    state: ProviderGroupMappingsState;
    groupDirectory: IdentityGroupDirectory;
    header: Snippet<[Snippet | undefined]>;
  } = $props();

  type MappingRecord = ProviderGroupMappingsState['rows'][number] & { number: number };

  const records = $derived(state.rows.map((row, index): MappingRecord => ({ ...row, number: index + 1 })));

  const suggestions = new ProviderGroupSuggestions(untrack(() => groupDirectory), (error): boolean => state.handleAccessLoss(error));
  onDestroy(suggestions.close);

  const editorId = $props.id();
  const addButtonId = `${editorId}-add-mapping`;
  const resetButtonId = `${editorId}-reset-mappings`;
  const feedbackId = `${editorId}-feedback`;
  const formDescriptionId = `${editorId}-form-description`;

  function editButtonId(id: number): string {
    return `${editorId}-edit-mapping-${id}`;
  }

  function removeButtonId(id: number): string {
    return `${editorId}-remove-mapping-${id}`;
  }

  async function restoreFocus(openerId: string): Promise<void> {
    await tick();
    const target = document.getElementById(openerId);
    if (target instanceof HTMLButtonElement && !target.disabled) {
      target.focus();
    } else {
      const add = document.getElementById(addButtonId);
      if (add instanceof HTMLButtonElement && !add.disabled) add.focus();
      else add?.closest('header')?.querySelector('h2')?.focus();
    }
  }

  async function cancel(openerId: string): Promise<void> {
    if (state.saving) return;
    state.closeInteraction();
    suggestions.close();
    await restoreFocus(openerId);
  }

  async function submit(openerId: string): Promise<void> {
    if (!state.canSubmit) return;
    suggestions.close();
    const saved = state.submit();
    await tick();
    document.getElementById(feedbackId)?.focus();
    if (await saved) {
      await restoreFocus(openerId);
    } else {
      await tick();
      document.getElementById(feedbackId)?.focus();
    }
  }

  function submitForm(event: SubmitEvent, openerId: string): void {
    event.preventDefault();
    void submit(openerId);
  }

  function focusAccessFailure(node: HTMLElement): void {
    node.focus();
  }
</script>

{#snippet addMapping()}
  <Button id={addButtonId} disabled={!state.editable} onclick={state.openAdd}><PlusIcon />Add mapping</Button>
{/snippet}

{@render header(state.ready ? addMapping : undefined)}

{#if state.loading}
  <p role="status">Loading provider group mappings…</p>
{/if}
{#if state.failure}
  <p class="admin-message admin-message--error" role="alert" tabindex="-1" {@attach state.accessLost ? focusAccessFailure : undefined}>{state.failure}</p>
{/if}
{#if state.canRetry}
  <Button variant="secondary" onclick={state.load}>Try again</Button>
{/if}

{#if state.ready}
  {#if !state.form && !state.removalTarget}
    {@render catalogueFeedback()}
  {/if}

  <AdminRecordList items={records} keyOf={({ id }): string => String(id)} label="Group mappings" recordHeading="Provider value" detailHeading="Umbod group" emptyMessage="No mappings.">
    {#snippet identity({ mapping }: MappingRecord)}
      <span class="sr-only">Provider value: </span><span class="mapping-value">{mapping.external_value}</span>
    {/snippet}
    {#snippet detail({ mapping }: MappingRecord)}
      <span class="group-label">Umbod group: </span><span class="mapping-value">{state.groupLabel(mapping.group_id)}</span>
    {/snippet}
    {#snippet actions({ id, number }: MappingRecord)}
      {@const editLabel = `Edit mapping ${number}`}
      {@const removeLabel = `Remove mapping ${number}`}
      <Button id={editButtonId(id)} variant="secondary" size="compact" iconOnly aria-label={editLabel} tooltip={editLabel} disabled={!state.editable} onclick={(): void => state.openEdit(id)}>
        <svg aria-hidden="true" focusable="false" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="m14 6 4 4M4 20l4.5-1 11-11a2.8 2.8 0 0 0-4-4l-11 11L4 20Z" /></svg>
      </Button>
      <Button id={removeButtonId(id)} variant="danger" size="compact" iconOnly aria-label={removeLabel} tooltip={removeLabel} disabled={!state.editable} onclick={(): void => state.requestRemoval(id)}>
        <svg aria-hidden="true" focusable="false" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18M9 6V4h6v2M5 6l1 14h12l1-14M10 10v6M14 10v6" /></svg>
      </Button>
    {/snippet}
  </AdminRecordList>
  {#if state.hasOverride}
    <Button id={resetButtonId} variant="danger" disabled={!!state.resetTarget || !!state.form || !!state.removalTarget} onclick={state.requestReset}>Reset to built-in default</Button>
  {/if}
  <p class="save-status" role="status">{state.success ?? ''}</p>
{/if}

{#if state.resetTarget}
  <DeletionModal target={state.resetTarget}
    onclose={(unverified): void => {
      if (unverified) void state.refreshAfterReview();
      else void cancel(resetButtonId);
    }}
    onstale={state.refreshAfterReview}
    ondeleted={(): void => { void state.refreshAfterReview('Provider group mappings reset to the built-in default.'); }} />
{:else if state.form}
  {@const form = state.form}
  {@const lookup = suggestions.view}
  {@const openerId = form.kind === 'edit' ? editButtonId(form.id) : addButtonId}
  <ModalShell title={form.kind === 'add' ? 'Add mapping' : 'Edit mapping'} titleId={`${editorId}-form-title`} descriptionId={formDescriptionId} close={(): void => { void cancel(openerId); }} closeDisabled={state.saving} --modal-width="28rem" --modal-overflow="auto">
    <form class="mapping-form" onsubmit={(event): void => submitForm(event, openerId)}>
      <p id={formDescriptionId}>Saving this mapping changes who can access Umbod groups.</p>
      <Select
        label="Provider value"
        value={form.mapping.external_value}
        options={lookup.options}
        emptyMessage={lookup.emptyMessage}
        disabled={!state.canEditForm}
        onchange={(value: string): void => state.changeForm('external_value', value)}
        freeText={{
          placeholder: 'Type a provider value',
          suggestionsLabel: 'Observed from logins',
          status: lookup.status,
          onopen: (): void => suggestions.search(''),
          oninput: suggestions.search,
          onclose: suggestions.close
        }}
      />
      <Select options={state.groupOptions(form.mapping.group_id)} label="Umbod group" accessibleName="Umbod group" value={form.mapping.group_id} disabled={!state.canEditForm} onchange={(value: string): void => state.changeForm('group_id', value)} />
      {@render feedback('Saving mapping…')}
      <div class="dialog-actions">
        <Button type="button" variant="secondary" data-dialog-cancel disabled={state.saving} onclick={(): void => { void cancel(openerId); }}>Cancel</Button>
        <Button type="submit" disabled={!state.canSubmit}>Save mapping</Button>
      </div>
    </form>
  </ModalShell>
{:else if state.removalTarget}
  {@const removalTarget = state.removalTarget}
  {@const openerId = removeButtonId(removalTarget.id)}
  <ModalShell title="Delete mapping?" titleId={`${editorId}-confirmation-title`} descriptionId={`${editorId}-confirmation-description`} close={(): void => { void cancel(openerId); }} closeDisabled={state.saving} role="alertdialog" --modal-width="28rem" --modal-overflow="auto">
    <div class="mapping-warning" id={`${editorId}-confirmation-description`}>
      <svg aria-hidden="true" focusable="false" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M10.3 4.6 2.6 18a2 2 0 0 0 1.7 3h15.4a2 2 0 0 0 1.7-3L13.7 4.6a2 2 0 0 0-3.4 0ZM12 9v4m0 4h.01" /></svg>
      <div>
        <p class="delete-target">Provider value: <strong>{removalTarget.mapping.external_value}</strong></p>
        <p class="delete-target">Umbod group: <strong>{state.groupLabel(removalTarget.mapping.group_id)}</strong></p>
        <p>Users who rely on this mapping may lose access to the Umbod group when it is deleted.</p>
      </div>
    </div>
    {@render feedback('Deleting mapping…')}
    <div class="dialog-actions">
      <Button variant="secondary" data-dialog-cancel disabled={state.saving} onclick={(): void => { void cancel(openerId); }}>Cancel</Button>
      <Button variant="danger" disabled={!state.canSubmit} onclick={(): void => { void submit(addButtonId); }}>Delete mapping</Button>
    </div>
  </ModalShell>
{/if}

{#snippet feedback(pendingMessage: string)}
  {#if state.saving}
    <p id={feedbackId} tabindex="-1" role="status">{pendingMessage}</p>
  {:else if state.writeFailure}
    <p id={feedbackId} tabindex="-1" class="admin-message admin-message--error" role="alert">{state.writeFailure}</p>
  {/if}
  {#if state.validationMessage && !state.saving}
    <p class="validation" role="status">{state.validationMessage}</p>
  {/if}
  {@render catalogueFeedback()}
{/snippet}

{#snippet catalogueFeedback()}
  {#if state.catalogueStatus === 'loading'}
    <p role="status">Loading registered groups…</p>
  {:else if state.catalogueStatus === 'failed'}
    <div class="catalogue-error">
      <p role="alert">Could not load registered groups.</p>
      <Button variant="secondary" size="compact" onclick={state.loadGroups}>Retry loading groups</Button>
    </div>
  {/if}
{/snippet}

<style>
  p { color: var(--admin-muted); font-size: 13px; line-height: 1.5; margin: 0; }
  .catalogue-error { align-items: center; display: flex; flex-wrap: wrap; gap: 0.5rem; margin-bottom: 0.75rem; }
  .mapping-warning { align-items: flex-start; background: var(--admin-warning-bg); border: 1px solid var(--admin-warning-border); border-radius: var(--admin-radius); color: var(--admin-warning-text); display: flex; gap: 0.75rem; margin: 1rem 0; padding: 0.75rem; }
  .mapping-warning svg { flex: none; }
  .mapping-warning p { color: inherit; overflow-wrap: anywhere; }
  .delete-target { margin-bottom: 0.25rem; white-space: pre-wrap; }
  .dialog-actions { display: flex; flex-wrap: wrap; gap: 0.5rem; justify-content: flex-end; }
  .mapping-form { display: grid; gap: 1rem; padding-top: 1rem; }
  .mapping-value { white-space: pre-wrap; }
  .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
  .group-label { color: var(--admin-muted); font-size: 0.8rem; font-weight: 650; }
  @container (width > 28.75rem) {
    .group-label { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
  }
  .validation { color: var(--admin-warning-text); }
  .save-status:not(:empty) { margin-top: 0.75rem; }
</style>
