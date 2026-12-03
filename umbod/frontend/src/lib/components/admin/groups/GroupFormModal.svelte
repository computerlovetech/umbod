<script lang="ts">
  import AdminConfigurationField from '#lib/components/admin/shared/AdminConfigurationField.svelte';
  import ModalShell from '#lib/components/shared/ModalShell.svelte';
  import Form from '#lib/components/admin/shared/Form.svelte';
  import LoadingButton from '#lib/components/admin/shared/LoadingButton.svelte';
  import type { GroupsState } from './groups-state.svelte';

  let { state }: { state: GroupsState } = $props();

  function inputValue(event: Event): string {
    return (event.currentTarget as HTMLInputElement | HTMLTextAreaElement).value;
  }

  function submit(event: SubmitEvent): void {
    event.preventDefault();
    void state.save();
  }
</script>

<ModalShell
  title={state.isEditing ? 'Edit group' : 'Create group'}
  titleId="group-form-title"
  close={state.cancel}
>
  {#snippet children()}
    {#snippet fields()}
      <fieldset disabled={state.pending}>
        <AdminConfigurationField
          id="group-id"
          name="group_id"
          label="Group ID"
          value={state.groupId}
          readonly={state.isEditing}
          required
          helperText="The ID cannot be changed after creation."
          oninput={(event) => state.setGroupId(inputValue(event))}
        />
        <AdminConfigurationField
          id="group-label"
          name="label"
          label="Label"
          value={state.label}
          maxlength={200}
          required
          oninput={(event) => state.setLabel(inputValue(event))}
        />
        <div class="description-field">
          <label for="group-description">Description</label>
          <textarea
            id="group-description"
            name="description"
            value={state.description}
            maxlength="2000"
            oninput={(event) => state.setDescription(inputValue(event))}
          ></textarea>
        </div>
      </fieldset>
      {#if state.error}<p class="error" role="alert">{state.error}</p>{/if}
      {#if state.conflict}
        <LoadingButton label="Reload latest revision" loading={false} disabled={state.pending} variant="secondary" onclick={state.reloadRevision} />
      {/if}
      {#if state.message}<p class="message" role="status">{state.message}</p>{/if}
    {/snippet}
    {#snippet actions()}
      <LoadingButton label="Cancel" loading={false} disabled={state.pending} variant="secondary" onclick={state.cancel} />
      <LoadingButton type="submit" label="Save group" loadingLabel="Saving…" loading={state.pending} disabled={!state.canSave} />
    {/snippet}
    <Form onsubmit={submit} {fields} {actions} />
  {/snippet}
</ModalShell>

<style>
  fieldset { border: 0; display: grid; gap: 1rem; margin: 0; min-width: 0; padding: 0; }
  .description-field { display: grid; gap: 7px; }
  label { color: var(--admin-ink); font-size: 13px; font-weight: 650; line-height: 1.4; }
  textarea { background: var(--admin-panel); border: 1px solid var(--admin-border-strong); border-radius: var(--admin-radius); box-sizing: border-box; color: var(--admin-ink); font: inherit; font-size: 14px; min-height: 100px; padding: 10px 12px; resize: vertical; width: 100%; }
  textarea:focus-visible { border-color: var(--admin-accent); outline: 3px solid var(--admin-focus); }
  .error { background: var(--admin-danger-bg); border-radius: 8px; color: var(--admin-danger-text); font-size: 13px; margin: 0; padding: 9px 10px; }
  .message { color: var(--admin-muted); font-size: 13px; margin: 0; }
</style>
