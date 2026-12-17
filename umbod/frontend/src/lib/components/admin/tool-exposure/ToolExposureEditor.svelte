<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import type { GroupCatalogue } from '#lib/admin/groups/port.js';
  import type { ExposureMode, ToolExposureAdapter } from '#lib/admin/tool-exposure.js';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import LoadingButton from '#lib/components/primitives/buttons/LoadingButton.svelte';
  import Select from '#lib/components/primitives/selection/Select.svelte';
  import ModalShell from '#lib/components/shared/ModalShell.svelte';
  import SegmentedRadio from '#lib/components/shared/SegmentedRadio.svelte';
  import { ToolExposureState } from './tool-exposure-state.svelte';

  let { targetName, adapter, groups, modes, handleAccessLoss, close }: {
    targetName: string;
    adapter: ToolExposureAdapter;
    modes?: readonly ExposureMode[];
    groups?: Pick<GroupCatalogue, 'list'>;
    handleAccessLoss?: (error: unknown) => boolean;
    close: () => void;
  } = $props();

  const id = $props.id();
  const state = untrack(() => new ToolExposureState(adapter, groups, modes, handleAccessLoss));

  onMount(() => {
    void state.load();
    return state.dispose;
  });

  async function save(): Promise<void> {
    if (await state.save()) close();
  }

  function selectMode(value: string, group?: string): void {
    const option = state.modes.find((item) => item.value === value);
    if (option) state.change(option.value, group);
  }
</script>

{#snippet controls(mode: ExposureMode, group?: string)}
  {@const scope = group === undefined ? 'default' : 'group ' + group}
  <SegmentedRadio label="Mode" accessibleName={'Mode for ' + scope} size="compact"
    options={state.modes} value={mode} disabled={state.locked} onchange={(value: string) => selectMode(value, group)} />
{/snippet}

<ModalShell title={`${groups ? 'Tool exposure' : 'Default tool exposure'} · ${targetName}`} titleId={id} {close} closeDisabled={state.saving}>
  <div class="content">
    {#if state.loading}
      <p role="status">Loading tool exposure…</p>
    {:else if state.ready}
      <section>
        <div class="row">
          <h3>Default</h3>
          {#if state.canReset}
            <Button variant="quiet" size="compact" disabled={state.locked} onclick={state.reset}>
              {groups ? 'Reset to defaults' : 'Reset default to Direct'}
            </Button>
          {/if}
        </div>
        {@render controls(state.draft.mode)}
      </section>
      {#if groups}
        <section>
          <h3>Group overrides</h3>
          <Select label="Add group override" value="" disabled={state.locked || !state.available.length}
            options={[{ value: '', label: state.available.length ? 'Select a registered group' : 'No more groups available', disabled: true }, ...state.available]}
            onchange={state.add} />
          {#each Object.entries(state.draft.groups) as [group, rule] (group)}
            <div class="override">
              <div class="row">
                <strong>{state.groupLabel(group)}</strong>
                <Button variant="quiet" size="compact" aria-label={'Remove override for ' + group}
                  disabled={state.locked} onclick={() => state.remove(group)}>Remove override</Button>
              </div>
              {@render controls(rule.mode, group)}
            </div>
          {/each}
        </section>
      {/if}
    {/if}
  </div>
  {#if state.message}
    <div class="row error">
      <p role="alert">{state.message}</p>
      <Button variant="secondary" size="compact" onclick={state.load}>Reload</Button>
    </div>
  {/if}
  <footer>
    <Button variant="secondary" data-dialog-cancel disabled={state.saving} onclick={close}>Cancel</Button>
    <LoadingButton label="Save" loadingLabel="Saving…" loading={state.saving} disabled={!state.canSave} onclick={save} />
  </footer>
</ModalShell>

<style>
  .content, section, .override { display: grid; gap: .875rem; grid-template-columns: minmax(0, 1fr); }
  .content { font-size: .875rem; min-height: 0; overflow-y: auto; padding: 1rem .25rem; }
  .row, footer { align-items: center; display: flex; flex-wrap: wrap; gap: .5rem; justify-content: space-between; }
  section + section, footer { border-top: 1px solid var(--admin-border); padding-top: 1rem; }
  h3, p { margin: 0; }
  h3 { font-size: 1rem; }
  strong { overflow-wrap: anywhere; white-space: pre-wrap; }
  .override { border: 1px solid var(--admin-border); border-radius: var(--admin-radius); padding: .75rem; }
  .error { color: var(--admin-danger-text); font-size: .875rem; margin-bottom: 1rem; }
  .error p { flex: 1 1 14rem; }
  footer { justify-content: flex-end; }
</style>
