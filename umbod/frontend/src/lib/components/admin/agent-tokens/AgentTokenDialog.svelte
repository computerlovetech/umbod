<script lang="ts">
  import Checkbox from '#lib/components/shared/Checkbox.svelte';
  import CopyableValue from '#lib/components/admin/connectors/CopyableValue.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import Form from '#lib/components/admin/shared/Form.svelte';
  import LoadingButton from '#lib/components/primitives/buttons/LoadingButton.svelte';
  import Select from '#lib/components/primitives/selection/Select.svelte';
  import ModalShell from '#lib/components/shared/ModalShell.svelte';
  import TextField from '#lib/components/shared/TextField.svelte';
  import type { AgentTokensState } from './agent-tokens-state.svelte.js';

  let { state }: { state: AgentTokensState } = $props();
  const id = $props.id();
  const dialog = $derived(state.dialog);
  const titles = {
    closed: '',
    create: 'Create agent',
    edit: 'Edit agent',
    rotate: 'Rotate agent token',
    revoke: 'Revoke agent token?',
    delete: 'Delete agent token?'
  };
  const title = $derived(dialog.kind === 'issued' ? dialog.title : titles[dialog.kind]);

  function submit(event: SubmitEvent): void {
    event.preventDefault();
    if (event.currentTarget instanceof HTMLFormElement) void state.save(new FormData(event.currentTarget));
  }
</script>

<ModalShell {title} titleId={`${id}-title`} close={state.close} closeDisabled={state.pending} --modal-overflow="auto">
  {#if dialog.kind === 'issued'}
    <div class="result">
      <p>Copy this token now. It won’t be shown again.</p>
      <CopyableValue value={dialog.token} inlineLabel="agent token" />
      <div class="actions"><Button variant="secondary" onclick={state.close} {@attach (button: HTMLButtonElement): void => button.focus()}>Done</Button></div>
    </div>
  {:else if dialog.kind === 'revoke' || dialog.kind === 'delete'}
    <div class="result">
      {#if dialog.kind === 'delete'}
        <p>Delete the revoked token for <strong>{dialog.agent.display_name}</strong>?</p>
      {:else}
        <p>Revoke the token for <strong>{dialog.agent.display_name}</strong>? It will stop working on the next request.</p>
      {/if}
      <p>Agent ID: <code>{dialog.agent.agent_id}</code></p>
      <div class="actions">
        <Button variant="secondary" data-dialog-cancel disabled={state.pending} onclick={state.close}>Cancel</Button>
        {#if dialog.kind === 'delete'}
          <LoadingButton variant="danger" label="Delete token" loadingLabel="Deleting…" loading={state.pending} onclick={state.deleteRevoked} />
        {:else}
          <LoadingButton variant="danger" label="Revoke token" loadingLabel="Revoking…" loading={state.pending} onclick={state.revoke} />
        {/if}
      </div>
    </div>
  {:else}
    {#snippet fields()}
      <fieldset disabled={state.pending}>
        {#if dialog.kind === 'create' || dialog.kind === 'edit'}
          <TextField id={`${id}-name`} name="display_name" label="Agent name" value={dialog.kind === 'edit' ? dialog.agent.display_name : ''} oninput={state.markDirty} required />
          {#if dialog.kind === 'edit' && state.staleGroups(dialog.agent).length}
            <fieldset>
              <legend>Remove stale memberships to restore access</legend>
              {#each state.staleGroups(dialog.agent) as stale (stale.group_id)}
                <Checkbox id={`${id}-remove-${encodeURIComponent(stale.group_id)}`} label={`Remove ${stale.group_id} (${stale.instance_id})`} checked={!state.isSelected(stale)} onchange={() => state.toggle(stale)} />
              {/each}
            </fieldset>
          {/if}
          {#if state.groups.length}
            <fieldset class="groups">
              <legend class="form-field-label">Groups (optional)</legend>
              {#each state.groups as group (group.group_id)}
                <Checkbox id={`${id}-group-${encodeURIComponent(group.group_id)}`} inline
                  label={group.label === group.group_id ? group.label : `${group.label} (${group.group_id})`}
                  checked={state.isSelected(group)} disabled={!state.isCurrent(group)} onchange={() => state.toggle(group)} />
              {/each}
            </fieldset>
          {/if}
        {:else if dialog.kind === 'rotate'}
          <p>Issue a new token for <strong>{dialog.agent.display_name}</strong>. Any current token will stop working on the next request.</p>
          <p>Agent ID: <code>{dialog.agent.agent_id}</code></p>
        {/if}
        {#if dialog.kind !== 'edit'}
          <Select label="Token expiration" options={state.expirationOptions} value={state.expiration} onchange={state.selectExpiration} disabled={state.pending} />
        {/if}
      </fieldset>
      {#if state.error}<p class="admin-message admin-message--error" role="alert">{state.error}</p>{/if}
    {/snippet}
    {#snippet actions()}
      <Button variant="secondary" data-dialog-cancel disabled={state.pending} onclick={state.close}>Cancel</Button>
      <LoadingButton type="submit" disabled={state.staleSelection} label={dialog.kind === 'edit' ? 'Save changes' : dialog.kind === 'rotate' ? 'Rotate token' : 'Create agent'} loadingLabel="Saving…" loading={state.pending} />
    {/snippet}
    <Form onsubmit={submit} {fields} {actions} />
  {/if}
</ModalShell>

<style>
  p { color: var(--admin-muted); font-size: 14px; line-height: 1.55; margin: 0; }
  .result { display: grid; gap: 1rem; margin-top: 1.25rem; }
  fieldset { display: grid; gap: 1rem; border: 0; padding: 0; margin: 0; min-width: 0; }
  .groups { gap: .5rem; font-size: 14px; }
  legend { margin-bottom: .5rem; }
  .actions { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: .75rem; }
</style>
