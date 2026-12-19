<script lang="ts">
  import PortableHttpTokenFields from '#lib/components/domains/connectors/portable/PortableHttpTokenFields.svelte';
  import PortableHttpDestinationFields from '#lib/components/domains/connectors/portable/PortableHttpDestinationFields.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import type { TargetEditor } from './target-editors.js';
  import { PortableHttpAuthenticationState } from './portable-http-authentication-state.svelte.js';

  let { editor, reload, disabled }: { editor: TargetEditor; reload: () => Promise<void>; disabled: boolean } = $props();
  const state = $derived.by(() => {
    if (!(editor instanceof PortableHttpAuthenticationState)) throw new Error('Invalid HTTP editor');
    return editor;
  });
  const id = $props.id();
  const storedLabels = { none: 'No authentication', bearer: 'Bearer token stored', oauth2: 'OAuth2 credentials stored', header_token: 'Header token stored' };
</script>

<div class="targets">
    {#if state.notice}
      {@const saved = state.notice.kind === 'success'}
      <p class={saved ? 'success' : 'error'} role={saved ? 'status' : 'alert'}>{state.notice.message}</p>
      {#if !saved && state.reloadAllowed}
        <div><Button variant="secondary" size="compact" {disabled} onclick={reload}>Reload HTTP authentication</Button></div>
      {/if}
    {/if}
    {#each state.targets as target (target.id)}
      {@const targetId = `${id}-${target.id}`}
      <section aria-labelledby={targetId}>
        <div class="row">
          <h4 id={targetId}>{target.id}</h4>
          {#if target.unavailable && !target.remove}
            <span class="error">Stored credentials unavailable</span>
          {:else}
            <span>{target.remove ? 'Will be removed' : target.stored ? storedLabels[target.stored.authentication_type] : 'Not configured'}</span>
          {/if}
        </div>
        <p>{target.description}</p>
        {#if !target.remove}
          {@const draft = target.input}
          <PortableHttpDestinationFields id={targetId} origin={draft.origin} originInvalid={draft.originInvalid}
            authenticationType={draft.authenticationType} allowed={draft.allowed} requirement={draft.requirements.authentication} {disabled}
            changeOrigin={draft.changeOrigin} changeAuthentication={draft.changeAuthentication} />
          <PortableHttpTokenFields id={targetId} {draft} required={target.tokenRequired}
            readonly={disabled || !draft.destination} />
        {/if}
        {#if target.stored || target.unavailable}
          <div class="actions">
            <Button variant={target.remove ? 'secondary' : 'danger'} size="compact" {disabled}
              onclick={() => state.toggleRemoval(target.id)}>{target.remove ? 'Undo removal' : 'Remove'}</Button>
          </div>
        {/if}
      </section>
    {/each}
</div>

<style>
  .targets { display: grid; gap: .75rem; }
  .row, .actions { align-items: center; display: flex; flex-wrap: wrap; gap: .5rem; justify-content: space-between; }
  .actions { justify-content: flex-end; }
  h4, p { margin: 0; }
  h4 { font: 650 .875rem var(--admin-mono); }
  p, span { color: var(--admin-muted); font-size: .875rem; overflow-wrap: anywhere; }
  .error { color: var(--admin-danger); }
  .success { color: var(--admin-accent); }
  section { background: var(--admin-soft); border-radius: var(--admin-radius); display: grid; gap: .75rem; min-width: 0; padding: .75rem; }
</style>
