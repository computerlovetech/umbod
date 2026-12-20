<script lang="ts">
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import LoadingButton from '#lib/components/primitives/buttons/LoadingButton.svelte';
  import DelayedSpinner from '#lib/components/primitives/loading/DelayedSpinner.svelte';
  import Select from '#lib/components/primitives/selection/Select.svelte';
  import ConnectorIcon from '#lib/components/domains/connectors/ConnectorIcon.svelte';
  import BuiltInIcon from '../tool-exposure/BuiltInIcon.svelte';
  import AdminRecordList from '../shared/AdminRecordList.svelte';
  import { modeLabels } from '../tool-exposure/tool-exposure-state.svelte';
  import { modeOptions, type ExposureRow, type GroupExposureState } from './group-exposure-state.svelte';

  let { state }: { state: GroupExposureState } = $props();
</script>

{#snippet records(label: string, rows: ExposureRow[], heading: string)}
  <AdminRecordList --record-actions-width="7rem" items={rows} keyOf={(row: ExposureRow): string => row.id} {label}
    recordHeading={heading} detailHeading="Group mode" actionsHeading="Source" emptyMessage="No configurable tools." busy={state.saving}>
    {#snippet identity(row: ExposureRow)}
      <div class="identity">
        {#if row.icon.kind === 'builtin'}
          <BuiltInIcon provider={row.icon.provider} />
        {:else}
          <ConnectorIcon label={row.name} dataUrl={row.icon.url} />
        {/if}
        <div class="name">{row.name}
          {#if row.directOnly}<small>File uploads require Direct</small>
          {:else if row.mode !== 'inherit'}<small>Default: {modeLabels[row.defaultMode]}</small>{/if}
        </div>
      </div>
    {/snippet}
    {#snippet detail(row: ExposureRow)}
      <Select label="" accessibleName={`Tool exposure for ${row.name}`} compact
        options={modeOptions(row)} value={row.mode} disabled={!state.canEdit}
        onchange={(value: string): void => state.select(row, value)} />
    {/snippet}
    {#snippet actions(row: ExposureRow)}
      {#if row.mode === 'inherit'}
        <span class="source">Default</span>
      {:else}
        <span class="source override">Override</span>
        <Button size="compact" variant="quiet" iconOnly aria-label={`Use default for ${row.name}`} tooltip="Use default"
          disabled={!state.canEdit} onclick={(): void => state.select(row, 'inherit')}>
          <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" stroke="currentColor" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 5v6h6M4 11a8 8 0 1 1 2 7" /></svg>
        </Button>
      {/if}
    {/snippet}
  </AdminRecordList>
{/snippet}

<div class="exposure">
  <section>
    <h3>Built-in tools</h3>
    {#if state.catalogue.status === 'loading'}
      <DelayedSpinner active label="Loading built-in tools" />
    {:else if state.catalogue.status === 'failed'}
      <p role="alert">Could not load built-in tools.</p>
      <Button variant="secondary" onclick={state.catalogue.load}>Retry</Button>
    {:else if !state.catalogue.allowed}
      <p role="alert">{state.catalogue.status === 'expired' ? 'Sign in again to edit built-in tools.' : 'You do not have permission to edit built-in tools.'}</p>
    {:else}
      {@render records('Built-in tools', state.builtIns, 'Provider')}
      {#if state.unavailable.length}
        <p role="alert">Could not load: {state.unavailable.map((row) => row.provider.display_name).join(', ')}.</p>
        <Button variant="secondary" disabled={state.dirty || state.saving} onclick={state.catalogue.load}>Retry</Button>
      {/if}
    {/if}
  </section>
  <section>
    <h3>Connectors</h3>
    {#if state.connectors.editorStatus === 'loading'}
      <DelayedSpinner active label="Loading connector modes" />
    {:else if state.connectors.editorStatus === 'failed'}
      <p role="alert">{state.connectors.editorError}</p>
      <Button variant="secondary" onclick={state.connectors.retrySelection}>Retry</Button>
    {:else}
      {@render records('Connector tools', state.targets, 'Connector')}
    {/if}
    {#if state.connectors.saveMessage}<p role="alert">{state.connectors.saveMessage}</p>{/if}
  </section>
  {#if state.message}<p role="alert">{state.message}</p>{/if}
  <footer>
    {#if state.ready && state.overrides.length}
      <div class="reset"><Button variant="quiet" size="compact" disabled={!state.canEdit} onclick={state.reset}>Use all defaults</Button></div>
    {/if}
    {#if state.dirty}<Button variant="quiet" disabled={state.saving} onclick={state.discard}>Discard</Button>{/if}
    <LoadingButton label="Save changes" loadingLabel="Saving…" loading={state.saving} disabled={!state.canSave} onclick={state.save} />
  </footer>
</div>

<style>
  .exposure, section { display: grid; grid-template-columns: minmax(0, 1fr); gap: 1.5rem; }
  section { gap: .75rem; }
  footer { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem; justify-content: flex-end; }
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
