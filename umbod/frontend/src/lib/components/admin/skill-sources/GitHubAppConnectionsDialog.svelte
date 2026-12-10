<script lang="ts">
  import { tick } from 'svelte';
  import type { GitHubAppConnectionsState } from '#lib/admin/skill-sources/github-app-connections-state.svelte.js';
  import Button from '#lib/components/admin/shared/Button.svelte';
  import DelayedSpinner from '#lib/components/admin/shared/DelayedSpinner.svelte';
  import LoadingButton from '#lib/components/admin/shared/LoadingButton.svelte';
  import ModalShell from '#lib/components/shared/ModalShell.svelte';
  import PlusIcon from '#lib/components/shared/PlusIcon.svelte';
  import TextAreaField from '#lib/components/shared/TextAreaField.svelte';
  import TextField from '#lib/components/shared/TextField.svelte';

  let { state, close }: { state: GitHubAppConnectionsState; close: () => void } = $props();
  const id = $props.id();
  const numericFields = [
    { name: 'repository_id', label: 'Repository ID' },
    { name: 'app_id', label: 'App ID' },
    { name: 'installation_id', label: 'Installation ID' }
  ] as const;

  async function focus(id: string): Promise<void> {
    await tick();
    document.getElementById(id)?.focus({ preventScroll: true });
  }

  async function transition(action: () => void): Promise<void> {
    action();
    await focus(state.view.kind === 'inventory' ? id : `${id}-operation`);
  }

  function text(fields: FormData, name: string): string {
    const value = fields.get(name);
    return typeof value === 'string' ? value : '';
  }

  async function submit(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    if (!(event.currentTarget instanceof HTMLFormElement) || state.pending) return;
    const form = event.currentTarget;
    const keyField = form.querySelector('textarea');
    if (!keyField) return;
    const private_key = keyField.value;
    keyField.value = '';

    if (state.view.kind === 'rotate') {
      await state.rotate(private_key);
    } else {
      const fields = new FormData(form);
      await state.create({
        name: text(fields, 'name'),
        repository_url: text(fields, 'repository_url'),
        repository_id: Number(text(fields, 'repository_id')),
        app_id: Number(text(fields, 'app_id')),
        installation_id: Number(text(fields, 'installation_id')),
        private_key
      });
    }
    await focus(state.view.kind === 'inventory' ? id : `${id}-key`);
  }
</script>

<ModalShell title="GitHub App connections" titleId={id} closeDisabled={state.pending} {close}>
  <div class="content">
    {#if state.view.kind === 'inventory'}
      {#if state.notice}<p class="admin-message admin-message-success" role="status">{state.notice}</p>{/if}
      <div class="actions">
        <Button onclick={() => transition(state.startCreate)}><PlusIcon />New connection</Button>
      </div>
      {#if state.listStatus === 'loading'}
        <DelayedSpinner active={true} label="Loading GitHub App connections" inline />
      {:else if state.listStatus === 'failed'}
        <p class="admin-message admin-message-error" role="alert">Could not load GitHub App connections.</p>
        <Button variant="secondary" onclick={state.refresh}>Retry loading connections</Button>
      {:else if state.items.length === 0}
        <p>No GitHub App connections yet.</p>
      {/if}
      {#if state.items.length > 0}
        <ul aria-label="Saved GitHub App connections">
          {#each state.items as connection (connection.id)}
            <li>
              <div><strong>{connection.name}</strong><br />{connection.repository_url}</div>
              <Button variant="secondary" aria-label={`Rotate key for ${connection.name}`} onclick={() => transition(() => state.startRotation(connection.id))}>Rotate key</Button>
            </li>
          {/each}
        </ul>
      {/if}
    {:else if state.view.kind === 'create' || state.view.kind === 'rotate'}
      <h3 id={`${id}-operation`} tabindex="-1">{state.view.kind === 'rotate' ? `Rotate key for ${state.view.connection.name}` : 'New connection'}</h3>
      {#if state.error}<p class="admin-message admin-message-error" role="alert">{state.error}</p>{/if}
      <form method="POST" onsubmit={submit}>
        <fieldset disabled={state.pending}>
          {#if state.view.kind === 'create'}
            <TextField id={`${id}-name`} name="name" label="Name" value="" required />
            <TextField id={`${id}-url`} name="repository_url" label="Repository URL" value="" placeholder="https://github.com/owner/repository" required />
            {#each numericFields as field (field.name)}
              <TextField id={`${id}-${field.name}`} name={field.name} label={field.label} value="" inputmode="numeric" pattern="[0-9]+" required />
            {/each}
          {/if}
          <TextAreaField id={`${id}-key`} label="Private key (PEM)" value="" rows={5} autocomplete="off" spellcheck={false} autocapitalize="off" required />
        </fieldset>
        <div class="actions">
          <Button variant="secondary" disabled={state.pending} onclick={() => transition(state.back)}>Cancel</Button>
          <LoadingButton type="submit" loading={state.pending}
            label={state.view.kind === 'create' ? 'Create connection' : 'Replace private key'} loadingLabel="Checking GitHub App connection" />
        </div>
      </form>
    {/if}
  </div>
</ModalShell>

<style>
  .content { overflow: auto; padding: 1rem .25rem .25rem; }
  .actions { display: flex; flex-wrap: wrap; gap: .75rem; justify-content: flex-end; }
  fieldset { display: grid; gap: .875rem; border: 0; margin: 0 0 1rem; min-width: 0; padding: 0; }
  ul { display: grid; gap: .75rem; padding: 0; list-style: none; }
  li { border-top: 1px solid var(--admin-border); display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: .75rem; overflow-wrap: anywhere; padding-top: .75rem; }
</style>
