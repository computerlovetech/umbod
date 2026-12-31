<script lang="ts">
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import LoadingButton from '#lib/components/primitives/buttons/LoadingButton.svelte';
  import DelayedSpinner from '#lib/components/primitives/loading/DelayedSpinner.svelte';
  import Select from '#lib/components/primitives/selection/Select.svelte';
  import ConnectorIcon from '#lib/components/domains/connectors/ConnectorIcon.svelte';
  import BuiltInIcon from '../tool-exposure/BuiltInIcon.svelte';
  import AdminRecordList from '../shared/AdminRecordList.svelte';
  import { modeLabels } from '../tool-exposure/tool-exposure-state.svelte';
  import AdminToggle from '../shared/AdminToggle.svelte';
  import { modeOptions, modeValue, type ExposureRow } from './exposure-editor.svelte';
  import type { GroupExposureState } from './group-exposure-state.svelte';
  import type { ManagedExposure } from './managed-exposure.svelte';

  let { state }: { state: GroupExposureState | ManagedExposure } = $props();
  const reasons = {
    enforced_direct: 'Direct required', target: 'Target override',
    groups: 'Granting groups', default: 'Deployment default'
  };
</script>

{#snippet records(label: string, rows: ExposureRow[], heading: string)}
  <AdminRecordList --record-actions-width="7rem" items={rows} keyOf={(row: ExposureRow): string => row.id} {label}
    recordHeading={heading} detailHeading={state.scope === 'group' ? 'Group mode' : 'Target mode'} actionsHeading="Source" emptyMessage="No configurable tools." busy={state.saving}>
    {#snippet identity(row: ExposureRow)}
      <div class="identity">
        {#if row.icon.kind === 'builtin'}
          <BuiltInIcon provider={row.icon.provider} />
        {:else}
          <ConnectorIcon label={row.name} dataUrl={row.icon.url} />
        {/if}
        <div class="name">{row.name}
          {#if row.evidence}
            {#if row.evidence.available}
              <small>Default: {modeLabels[row.defaultMode]}{row.directOnly ? ' · Direct required' : ''}</small>
            {:else}
              <small>Unavailable · Reset only</small>
            {/if}
          {:else if row.directOnly}<small>File uploads require Direct</small>
          {:else if row.mode !== 'inherit'}<small>Default: {modeLabels[row.defaultMode]}</small>{/if}
        </div>
      </div>
    {/snippet}
    {#snippet detail(row: ExposureRow)}
      {#if row.evidence && (!row.evidence.available || !state.editable)}
        <span>{row.mode === 'inherit' ? 'Inherit' : modeLabels[row.mode]}</span>
      {:else}
        <Select label="" accessibleName={`Tool exposure for ${row.name}`} compact
          options={modeOptions(row)} value={modeValue(row)} disabled={!state.canEdit}
          onchange={(value: string): void => state.select(row, value)} />
      {/if}
    {/snippet}
    {#snippet actions(row: ExposureRow)}
      {#if row.mode === 'inherit'}
        <span class="source">{row.evidence ? 'Inherited' : 'Default'}</span>
      {:else}
        <span class="source override">{state.scope === 'managed' && !state.enabled ? 'Staged' : 'Override'}</span>
        {#if state.editable}
          {@const action = row.evidence ? 'Inherit' : 'Use default'}
          <Button size="compact" variant="quiet" iconOnly aria-label={`${action} for ${row.name}`} tooltip={action}
            disabled={!state.canEdit} onclick={(): void => state.select(row, 'inherit')}>
            <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" stroke="currentColor" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 5v6h6M4 11a8 8 0 1 1 2 7" /></svg>
          </Button>
        {/if}
      {/if}
    {/snippet}
    {#snippet expandedContent(row: ExposureRow)}
      {#if row.evidence?.available}
        {@const evidence = row.evidence}
        <details>
          <summary>Saved effective mode: {evidence.effective}</summary>
          {#each evidence.operations as tool (tool.operation)}
            <div class="operation">
              <strong>{tool.operation} · {modeLabels[tool.mode]}</strong> · {reasons[tool.source]}
              {#if tool.direct_grant}<small>Direct grant</small>{/if}
              {#each tool.groups as group (group.instance_id)}
                <small>{evidence.label(group)} · {modeLabels[group.mode]}{group.inherited_default ? ' (default)' : ''}
                  · <code>{group.instance_id}</code></small>
              {/each}
            </div>
          {/each}
        </details>
      {/if}
    {/snippet}
  </AdminRecordList>
{/snippet}

<div class="exposure">
  {#if state.scope === 'group'}
    {#if state.builtIns.length}
      <section>
        <h3>Built-in tools</h3>
        {@render records('Built-in tools', state.builtIns, 'Provider')}
      </section>
    {/if}
  {:else if state.ready && state.gated}
    {@const editor = state}
    <div class="gate">
      <div>
        <h3>Tool exposure overrides</h3>
        <small>{editor.enabled ? 'Enabled' : 'Disabled · Choices are staged. Group and default modes still apply.'}</small>
      </div>
      {#if editor.editable}
        <AdminToggle checked={editor.enabled} ariaLabel="Enable tool exposure overrides" disabled={!editor.canEdit}
          onchange={(event: Event): void => {
            if (event.currentTarget instanceof HTMLInputElement) editor.setEnabled(event.currentTarget.checked);
          }} />
      {/if}
    </div>
  {/if}
  <section>
    <h3>Connectors</h3>
    {#if state.loading && !state.ready}
      <DelayedSpinner active label="Loading connector modes" />
    {:else if state.ready}
      {@render records('Connector tools', state.targets, 'Connector')}
    {/if}
  </section>
  {#if state.message}
    <div role="alert">
      <p>{state.message}</p>
      {#if state.scope === 'managed'}
        <Button variant="secondary" disabled={state.loading} onclick={state.reload}>{state.ready ? 'Reload permissions' : 'Retry'}</Button>
      {:else if state.retryable}
        <Button variant="secondary" onclick={state.retry}>Retry</Button>
      {/if}
    </div>
  {/if}
  {#if state.editable}
    <footer>
      {#if state.ready && state.overrides.length}
        <div class="reset"><Button variant="quiet" size="compact" disabled={!state.canEdit} onclick={state.reset}>{state.scope === 'group' ? 'Use all defaults' : 'Inherit all'}</Button></div>
      {/if}
      {#if state.dirty}<Button variant="quiet" disabled={state.saving || state.loading} onclick={state.discard}>Discard</Button>{/if}
      <LoadingButton label="Save changes" loadingLabel="Saving…" loading={state.saving} disabled={!state.canSave} onclick={state.save} />
    </footer>
  {:else if state.ready}
    <p>Tool exposure is read-only.</p>
  {/if}
</div>

<style>
  .exposure, section { display: grid; grid-template-columns: minmax(0, 1fr); gap: 1.5rem; }
  section { gap: .75rem; }
  footer { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem; justify-content: flex-end; }
  .gate { display: flex; align-items: center; justify-content: space-between; gap: .75rem; }
  details { padding: 0 1.15rem .9rem; font-size: .8125rem; overflow-wrap: anywhere; }
  summary { cursor: pointer; color: var(--admin-muted); }
  .operation { margin-top: .75rem; }
  .reset { margin-inline-end: auto; }
  h3, p { margin: 0; font-size: .9375rem; }
  .identity { display: flex; align-items: center; gap: .625rem; }
  .name { min-width: 0; font-weight: 600; }
  small, .source { color: var(--admin-muted); font-weight: 400; font-size: .8125rem; }
  small { display: block; margin-top: .2rem; }
  .source { display: inline-flex; gap: .375rem; align-items: center; }
  .source::before { content: ''; width: .43rem; height: .43rem; border-radius: 50%; background: var(--admin-border); }
  .override { color: var(--admin-accent); font-weight: 600; }
  .override::before { background: currentColor; }
  [role='alert'] { color: var(--admin-danger-text); }
</style>
