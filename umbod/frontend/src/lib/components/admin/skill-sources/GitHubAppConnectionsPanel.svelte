<script lang="ts">
  import { tick } from 'svelte';
  import type { GitHubAppConnection } from '#lib/admin/skill-sources/domain/github-app-connection-schemas.js';
  import type { GitHubAppConnectionsState } from '#lib/admin/skill-sources/github-app-connections-state.svelte.js';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import DelayedSpinner from '#lib/components/primitives/loading/DelayedSpinner.svelte';
  import LoadingButton from '#lib/components/primitives/buttons/LoadingButton.svelte';
  import PlusIcon from '#lib/components/shared/PlusIcon.svelte';
  import TextAreaField from '#lib/components/shared/TextAreaField.svelte';
  import TextField from '#lib/components/shared/TextField.svelte';

  let { state, back, focusStep, repositoryUrl = '', selection, done }: {
    state: GitHubAppConnectionsState;
    back: () => void;
    focusStep: () => Promise<void>;
    repositoryUrl?: string;
    done?: () => void | Promise<void>;
    selection?: {
      id: string;
      choose: (connection: GitHubAppConnection) => void;
      continueSetup: () => void;
    };
  } = $props();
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
    await focusStep();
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
      const created = await state.create({
        name: text(fields, 'name'),
        repository_url: text(fields, 'repository_url'),
        repository_id: Number(text(fields, 'repository_id')),
        app_id: Number(text(fields, 'app_id')),
        installation_id: Number(text(fields, 'installation_id')),
        private_key
      });
      if (created) selection?.choose(created);
    }
    if (state.view.kind === 'inventory' && done) await done();
    else if (state.view.kind === 'inventory') await focusStep();
    else await focus(`${id}-key`);
  }
</script>

<div {@attach state.observeInventory}>
  {#if state.view.kind === 'inventory'}
    <h3 id={id} tabindex="-1" data-skill-source-step>{selection ? 'Connect GitHub App' : 'Manage GitHub App connections'}</h3>
    {#if state.notice}<p class="admin-message admin-message-success" role="status">{state.notice}</p>{/if}
    <div class="actions">
      <Button variant="secondary" disabled={state.createNeedsInventory} onclick={() => transition(state.startCreate)}><PlusIcon />New connection</Button>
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
            {@const repositoryId = `${id}-repository-${connection.id}`}
            <li>
              <div>
                {#if selection}
                  <label><input type="radio" name={`${id}-connection`} checked={selection.id === connection.id} aria-describedby={repositoryId} onchange={() => selection?.choose(connection)} /> {connection.name}</label>
                {:else}
                  <strong>{connection.name}</strong>
                {/if}
                <div id={repositoryId}>{connection.repository_url}</div>
              </div>
              <Button variant="secondary" aria-label={`Rotate key for ${connection.name}`} onclick={() => transition(() => state.startRotation(connection.id))}>Rotate key</Button>
            </li>
          {/each}
        </ul>
      {/if}
      <div class="actions">
        <Button variant="secondary" onclick={back}>Back</Button>
        {#if selection}
          <Button disabled={!state.connection(selection.id)} onclick={selection.continueSetup}>Continue</Button>
        {/if}
      </div>
    {:else if state.view.kind === 'create' || state.view.kind === 'rotate'}
      <h3 tabindex="-1" data-skill-source-step>{state.view.kind === 'rotate' ? `Rotate key for ${state.view.connection.name}` : 'New connection'}</h3>
      {#if state.view.kind === 'create'}
        <p>Install the GitHub App on the repository with read access to Contents. This connection is saved independently of the source. <a href="https://umbod.ai/docs/self-host/operate/#github-app-skill-sources" target="_blank" rel="noopener noreferrer">Find the required IDs</a>.</p>
      {/if}
      {#if state.error}<p class="admin-message admin-message-error" role="alert">{state.error}</p>{/if}
      {#if state.reviewingInventory}
        <Button variant="secondary" onclick={state.refresh}>Check connection inventory</Button>
        {#if !state.createNeedsInventory}
          {#if state.items.length === 0}<p>No saved connections.</p>{:else}
            <ul aria-label="Saved GitHub App connections">
              {#each state.items as connection (connection.id)}
                <li>{connection.name} — {connection.repository_url}</li>
              {/each}
            </ul>
          {/if}
        {:else if state.listStatus === 'failed'}
          <p role="alert">Could not check the connection inventory.</p>
        {/if}
      {/if}
      <form method="POST" onsubmit={submit}>
        <fieldset disabled={state.pending}>
          {#if state.view.kind === 'create'}
            <TextField id={`${id}-name`} name="name" label="Name" value="" required />
            <TextField id={`${id}-url`} name="repository_url" label="Repository URL" value={repositoryUrl} placeholder="https://github.com/owner/repository" required />
            {#each numericFields as field (field.name)}
              <TextField id={`${id}-${field.name}`} name={field.name} label={field.label} value="" inputmode="numeric" pattern="[0-9]+" required />
            {/each}
          {/if}
          <TextAreaField id={`${id}-key`} label="Private key (PEM)" value="" rows={5} autocomplete="off" spellcheck={false} autocapitalize="off" required />
        </fieldset>
        <div class="actions">
          <Button variant="secondary" disabled={state.pending} onclick={() => transition(state.back)}>Back</Button>
          <LoadingButton type="submit" loading={state.pending} disabled={state.view.kind === 'create' && state.createNeedsInventory}
            label={state.view.kind === 'create' ? 'Create connection' : 'Replace private key'} loadingLabel="Checking GitHub App connection" />
        </div>
      </form>
    {/if}
</div>

<style>
  h3 { font-size: 1.125rem; margin: 0 0 .75rem; }
  label { font-weight: 600; }
  .actions:last-child { margin-top: 1rem; }
  .actions { display: flex; flex-wrap: wrap; gap: .75rem; justify-content: flex-end; }
  fieldset { display: grid; gap: .875rem; border: 0; margin: 0 0 1rem; min-width: 0; padding: 0; }
  ul { display: grid; gap: .75rem; padding: 0; list-style: none; }
  li { border-top: 1px solid var(--admin-border); display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: .75rem; overflow-wrap: anywhere; padding-top: .75rem; }
</style>
