<script lang="ts">
  import type { SdkRevisionReport } from '#lib/admin/sdk-connectors/domain/revision.js';
  import type { Snippet } from 'svelte';
  import ConnectorCapabilities from '../connectors/ConnectorCapabilities.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import Disclosure from '#lib/components/primitives/disclosure/Disclosure.svelte';
  import type { SdkRevisionState } from './sdk-revision-state.svelte.js';
  import {
    configurationRetentionCopy, revisionBlockerCopy, revisionFailureCopy, revisionSchemaWarning
  } from './sdk-revision-feedback.js';
  import SdkRevisionId from './SdkRevisionId.svelte';

  let { inspection, applyId, canConfirm, applying, onconfirm, confirmation }: {
    inspection: NonNullable<SdkRevisionState['inspection']>;
    applyId: string;
    canConfirm: boolean;
    applying: boolean;
    onconfirm: () => void;
    confirmation: Snippet<[boolean]>;
  } = $props();

  function changeCount(comparison: { added: unknown[]; removed: unknown[]; changed: unknown[] }): string {
    return `${comparison.added.length + comparison.removed.length + comparison.changed.length} changed`;
  }

  type Declaration = SdkRevisionReport['prompts']['added'][number];

  function readLabel(declaration: Declaration): string {
    if ('uri_template' in declaration && typeof declaration.uri_template === 'string') {
      const kind = declaration.uri_template.includes('{') ? 'Resource template' : 'Resource';
      return kind + ': ' + declaration.uri_template;
    }
    return 'Prompt: ' + declaration.name;
  }

  const fieldLabels = { upload: 'Upload parameter', description: 'Description', input_schema: 'Input schema', output_schema: 'Output schema' };
</script>

<div aria-busy={inspection.phase === 'loading' || applying}>
  <dl class="pair">
    <div><dt>Live revision</dt><dd><SdkRevisionId revisionId={inspection.pair.expected_active_revision_id} /></dd></div>
    <div><dt>Candidate revision</dt><dd><SdkRevisionId revisionId={inspection.pair.candidate_revision_id} /></dd></div>
  </dl>
  {#if inspection.phase === 'loading'}
    <p role="status">Loading revision comparison…</p>
  {:else if inspection.phase === 'failed'}
    <p class="notice" role="alert">{revisionFailureCopy[inspection.reason]}</p>
  {:else}
    {@const report = inspection.report}
    {@const { added, removed, changed } = report.tools}
    {@const changes = added.length + removed.length + changed.length}
    {@const schemaChanged = changed.some((tool) => tool.fields.some(({ field }) => field !== 'description'))}
    <p class="notice"><strong>This update replaces shared code.</strong> Existing capabilities can behave differently even when their definitions and HTTP access stay the same.</p>
    {#if added.length || report.prompts.added.length || report.resources.added.length}
      <p>New capabilities start disabled and ungranted.</p>
    {/if}
    {#if report.connection_test.before !== report.connection_test.after}
      <p>Connection test: <code>{report.connection_test.before || 'None'}</code> → <code>{report.connection_test.after || 'None'}</code></p>
    {/if}
    {#if schemaChanged}
      <p class="notice"><strong>Tool schemas changed.</strong> {revisionSchemaWarning}</p>
    {/if}
    {#if report.blockers.length}
      <div class="notice" role="alert">
        <strong>This revision cannot be applied.</strong>
        <ul>
          {#each report.blockers as blocker (`${blocker.code}:${blocker.operation_name ?? ''}`)}
            <li>{#if blocker.operation_name !== undefined}<code>{blocker.operation_name || '(unnamed tool)'}</code>: {/if}{revisionBlockerCopy[blocker.code]}</li>
          {/each}
        </ul>
      </div>
    {/if}
    <ConnectorCapabilities selected="tools" counts={{ tools: changeCount(report.tools), prompts: changeCount(report.prompts), resources: changeCount(report.resources) }}>
      {#snippet children(activeCapability)}
        {#if activeCapability === 'tools'}
          {#if changes === 0 && !report.blockers.length}
            <p>No visible tool changes. Applying this revision still replaces the live code.</p>
          {:else if changes === 0}
            <p>No visible tool changes.</p>
          {/if}
          <div class="changes">
            {#each added as operation (operation)}
              <article class="change row"><h4><code>{operation || '(unnamed tool)'}</code></h4><span class="badge">Added</span></article>
            {/each}
            {#each removed as operation (operation)}
              <article class="change row"><h4><code>{operation || '(unnamed tool)'}</code></h4><span class="badge">Removed</span></article>
            {/each}
            {#each changed as tool (tool.operation_name)}
              <article class="change">
                <div class="row"><h4><code>{tool.operation_name || '(unnamed tool)'}</code></h4><span class="badge">Changed</span></div>
                <dl>
                  {#each tool.fields as change (change.field)}
                    <dt>{fieldLabels[change.field]}</dt>
                    <dd>
                      {#if change.field === 'upload'}
                        <div class="definitions">
                          <p><strong>Before</strong>{change.before || 'No upload'}</p>
                          <p><strong>After</strong>{change.after || 'No upload'}</p>
                        </div>
                        {#if change.after}<p>File uploads require Direct exposure for all connector tools.</p>{/if}
                      {:else if change.field === 'description'}
                        <div class="definitions">
                          <p><strong>Before</strong>{change.before || 'No description'}</p>
                          <p><strong>After</strong>{change.after || 'No description'}</p>
                        </div>
                      {:else}
                        <Disclosure accessibleName={`Compare ${fieldLabels[change.field].toLowerCase()} for ${tool.operation_name}`}>
                          {#snippet label()}<span>View before and after</span>{/snippet}
                          <div class="definitions">
                            {#each [{ label: 'Before', value: change.before }, { label: 'After', value: change.after }] as definition (definition.label)}
                              <div><strong>{definition.label}</strong>
                                {#if definition.value === null}<p>No output schema declared.</p>
                                {:else}<pre>{JSON.stringify(definition.value, null, 2)}</pre>{/if}
                              </div>
                            {/each}
                          </div>
                        </Disclosure>
                      {/if}
                    </dd>
                  {/each}
                </dl>
              </article>
            {/each}
          </div>
        {:else}
          {@const comparison = activeCapability === 'prompts' ? report.prompts : report.resources}
          <div class="changes">
            {#each comparison.added as item (readLabel(item))}
              <article class="change">
                <div class="row"><h4><code>{readLabel(item)}</code></h4><span class="badge">Added</span></div>
                <pre>{JSON.stringify(item, null, 2)}</pre>
              </article>
            {/each}
            {#each comparison.removed as item (readLabel(item))}
              <article class="change row"><h4><code>{readLabel(item)}</code></h4><span class="badge">Removed</span></article>
            {/each}
            {#each comparison.changed as item (readLabel(item.before))}
              <article class="change">
                <div class="row"><h4><code>{readLabel(item.before)}</code></h4><span class="badge">Changed</span></div>
                <p>{item.fields.map((field) => field.replaceAll('_', ' ')).join(', ')}</p>
                <div class="definitions">
                  <div><strong>Before</strong><pre>{JSON.stringify(item.before, null, 2)}</pre></div>
                  <div><strong>After</strong><pre>{JSON.stringify(item.after, null, 2)}</pre></div>
                </div>
              </article>
            {/each}
            {#if !comparison.added.length && !comparison.removed.length && !comparison.changed.length}
              <p>No visible changes to {activeCapability}.</p>
            {/if}
          </div>
        {/if}
      {/snippet}
    </ConnectorCapabilities>
    {#each inspection.targets as target (target.kind)}
      <target.View review={target.review} {applying} />
    {/each}
    <div class="footer row">
      <div>
        <p>{configurationRetentionCopy(report.configuration)}</p>
        {#if !report.blockers.length}<p>Existing capability access stays in place. Runtime checks run during apply.</p>{/if}
      </div>
      {#if !report.blockers.length}
        <Button id={applyId} disabled={!canConfirm} onclick={onconfirm}>Apply revision</Button>
      {/if}
    </div>
    {@render confirmation(schemaChanged)}
  {/if}
</div>

<style>
  .row { align-items: center; display: flex; flex-wrap: wrap; gap: .75rem; justify-content: space-between; }
  h4, p, dd, dl { margin: 0; }
  h4 { font-size: 1rem; }
  code { font-family: var(--admin-mono); font-size: .875rem; overflow-wrap: anywhere; }
  p, dd, .pair dt { color: var(--admin-muted); }
  dt, .definitions strong { font-weight: 650; }
  .pair { display: flex; flex-wrap: wrap; gap: .5rem 1.5rem; margin: 1rem 0; }
  .pair dt, .footer { font-size: .8125rem; }
  .notice { background: var(--admin-warning-bg); border: 1px solid var(--admin-warning-border); border-radius: var(--admin-radius); color: var(--admin-warning-text); margin: .75rem 0; padding: .65rem .85rem; }
  ul { margin: .35rem 0 0; padding-inline-start: 1.25rem; }
  .changes { display: grid; gap: .65rem; }
  .change { border: 1px solid var(--admin-border); border-radius: var(--admin-radius); min-width: 0; padding: .85rem; }
  .change dt { margin-top: .75rem; }
  .definitions { display: grid; gap: .65rem; grid-template-columns: repeat(auto-fit, minmax(min(100%, 16rem), 1fr)); margin-top: .25rem; }
  .definitions > * { min-width: 0; overflow-wrap: anywhere; white-space: pre-wrap; }
  .definitions strong { display: block; font-size: .8125rem; }
  pre { background: var(--admin-soft); border-radius: var(--admin-radius); font: .8125rem var(--admin-mono); margin: .3rem 0 0; max-height: 18rem; overflow: auto; padding: .65rem; white-space: pre-wrap; }
  .badge { background: var(--admin-soft); border: 1px solid var(--admin-border); border-radius: 999px; font-size: .72rem; font-weight: 650; padding: .1rem .5rem; }
  .footer { border-top: 1px solid var(--admin-border); margin-top: 1rem; padding-top: .85rem; }
  .footer p + p { margin-top: .25rem; }
</style>
