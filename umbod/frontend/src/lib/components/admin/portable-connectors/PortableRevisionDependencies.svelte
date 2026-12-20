<script lang="ts">
  import type { RevisionDraft } from './revision-targets.js';
  import { HttpRevisionDraft } from './http-revision-draft.js';
  import { httpAuthenticationLabels, httpRequirementLabels } from '#lib/components/domains/connectors/portable/portable-setup-presentation.js';
  import PortableHttpDestinationFields from '#lib/components/domains/connectors/portable/PortableHttpDestinationFields.svelte';
  import PortableHttpTokenFields from '#lib/components/domains/connectors/portable/PortableHttpTokenFields.svelte';

  let { review, applying }: { review: RevisionDraft; applying: boolean } = $props();
  const { dependencies, drafts } = $derived.by(() => {
    if (!(review instanceof HttpRevisionDraft)) throw new Error('Invalid HTTP revision');
    return review;
  });

  const id = $props.id();
  const actions = { retain: 'Retain', configure: 'Configure', remove: 'Remove' };
</script>

<section>
  <h4>HTTP access</h4>
  {#if dependencies.raw_http}
    <p class="warning"><strong>Unrestricted relative paths.</strong> The connector can send GET and JSON POST requests to any relative path on the approved origins, not just named operations.</p>
  {/if}
  {#each dependencies.operations as operation (operation.name)}
    <div>
      <p>{!operation.before ? 'Added' : !operation.after ? 'Removed' : 'Changed'} HTTP operation: <code>{operation.name}</code></p>
      {#if operation.changed_fields.length}
        <p>Changed fields: {operation.changed_fields.map((field) => field.replaceAll('_', ' ')).join(', ')}</p>
      {/if}
      {#if operation.before}
        <p>Before: <code>{operation.before.method} {operation.before.target}{operation.before.path}</code></p>
      {/if}
      {#if operation.after}
        <p>After: <code>{operation.after.method} {operation.after.target}{operation.after.path}</code></p>
      {/if}
    </div>
  {/each}
  {#each dependencies.targets as target (target.target_id)}
    {@const draft = drafts.get(target.target_id)}
    {@const targetId = `${id}-${target.target_id}`}
    <fieldset>
      <legend>{actions[target.action]} <code>{target.target_id}</code></legend>
      <p>{target.description}</p>
      {#if target.origin && target.authentication_type}
        <p>{target.action === 'configure' ? 'Previous' : 'Current'}: <strong>{target.origin}</strong> · {httpAuthenticationLabels[target.authentication_type]}</p>
      {/if}
      {#if target.binding_exists && !target.origin}
        <p class="warning">The existing binding is unavailable. Applying this update permanently discards its saved credentials.</p>
      {/if}
      {#if target.token_endpoint}
        <p>Token endpoint: <code>{target.token_endpoint}</code></p>
        <p>Approved scopes: <code>{target.approved_scopes?.join(' ') || 'None'}</code></p>
      {/if}
      {#if !draft && target.authentication && target.authentication !== 'unspecified'}
        <p>Required authentication: {httpRequirementLabels[target.authentication]}</p>
      {/if}
      {#if !draft && target.scopes?.length}
        <p>Required scopes: <code>{target.scopes.join(' ')}</code></p>
      {/if}
      {#if draft}
        {#if target.origin}<p>Previous credentials will not be reused.</p>{/if}
        <PortableHttpDestinationFields id={targetId} origin={draft.origin} originInvalid={draft.originInvalid}
          allowed={draft.allowed} requirement={draft.requirements.authentication} authenticationType={draft.authenticationType} disabled={applying}
          changeOrigin={draft.changeOrigin} changeAuthentication={draft.changeAuthentication} />
        {#if draft.destination && draft.authenticationType !== 'none'}
          <p>Token destination: <strong>{draft.destination}</strong></p>
        {/if}
        <PortableHttpTokenFields id={targetId} {draft} required readonly={applying || !draft.destination} />
      {:else}
        {#each Object.entries(target.token_headers) as [slot, header] (slot)}
          <p>Header for <code>{slot}</code>: <code>{header}</code></p>
        {/each}
      {/if}
    </fieldset>
  {/each}
</section>

<style>
  section, fieldset { display: grid; gap: .65rem; min-width: 0; overflow-wrap: anywhere; }
  section { border-top: 1px solid var(--admin-border); margin-top: 1rem; padding-top: 1rem; }
  fieldset { border: 1px solid var(--admin-border); border-radius: var(--admin-radius); margin: 0; padding: .85rem; }
  h4, p { margin: 0; }
  legend { font-weight: 650; }
  code { font: .875rem var(--admin-mono); }
  p { color: var(--admin-muted); font-size: .875rem; }
  .warning { background: var(--admin-warning-bg); border: 1px solid var(--admin-warning-border); border-radius: var(--admin-radius); color: var(--admin-warning-text); padding: .65rem .85rem; }
</style>
