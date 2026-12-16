<script lang="ts">
  import Button from '#lib/components/primitives/buttons/Button.svelte';

  let { name, connectorId, revisionId, status, onPublish, onFinish }: {
    name: string;
    connectorId: string;
    revisionId: string;
    status: 'ready' | 'publishing' | 'rejected' | 'unknown' | 'published';
    onPublish: () => void;
    onFinish: () => void;
  } = $props();
</script>

<section aria-label="Connector publication">
  <p>Setup saved</p>
  <h2>{name}</h2>
  <dl>
    <dt>Connector ID</dt><dd>{connectorId}</dd>
    <dt>Reviewed revision</dt><dd>{revisionId}</dd>
  </dl>
  {#if status === 'unknown'}
    <p role="alert">Could not confirm publication. Check the connector’s status before trying again.</p>
  {:else if status === 'rejected'}
    <p role="alert">Publication was rejected. Your setup is still saved.</p>
  {:else if status === 'published'}
    <p role="status">Connector published.</p>
  {:else}
    <p>Publishing makes this connector available to people with access.</p>
  {/if}
  <div class="actions">
    {#if status === 'ready' || status === 'publishing'}
      <Button disabled={status === 'publishing'} onclick={onPublish}>
        {status === 'publishing' ? 'Publishing…' : 'Publish connector'}
      </Button>
    {/if}
    {#if status === 'published' || status === 'unknown'}
      <Button onclick={onFinish}>Finish</Button>
    {:else}
      <Button variant="secondary" disabled={status === 'publishing'} onclick={onFinish}>Finish without publishing</Button>
    {/if}
  </div>
</section>

<style>
  section { display: grid; gap: .75rem; min-width: 0; overflow-wrap: anywhere; }
  h2, p, dl, dd { margin: 0; }
  h2 { font-size: 1.125rem; }
  dl { display: grid; gap: .25rem; font-size: .875rem; }
  dt { color: var(--admin-muted); }
  dd { font-family: var(--admin-mono); }
  .actions { display: flex; flex-wrap: wrap; gap: .5rem; }
</style>
