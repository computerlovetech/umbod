<script lang="ts">
  import { resolve } from '$app/paths';
  import { accessPaths } from '#lib/workspace/access-navigation.js';
  import AdminRecordList from '../shared/AdminRecordList.svelte';
  import AdminSaveAction from '../shared/AdminSaveAction.svelte';
  import SkillSourceIdentity from '../skill-sources/SkillSourceIdentity.svelte';
  import SkillSourceRevision from '../skill-sources/SkillSourceRevision.svelte';
  import type { SkillGrantSource } from './skill-grant-sources.js';
  import AdminToggle from '../shared/AdminToggle.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import DelayedSpinner from '#lib/components/primitives/loading/DelayedSpinner.svelte';
  import type { SkillGrantsState } from './skill-grants-state.svelte.js';

  let { state, groupId }: { state: SkillGrantsState; groupId: string | null } = $props();
  const id = $props.id();

  function saveFeedback(): { message: string; tone: 'warning' | 'error' | 'muted' | 'saving'; icon: string } {
    if (state.pending) return { message: 'Saving changes…', tone: 'saving', icon: '' };
    if (state.changeNotice === 'write-failed') return { message: 'Couldn’t save all changes', tone: 'error', icon: '!' };
    if (state.hasUnsavedChanges) return { message: 'Unsaved changes', tone: 'warning', icon: '•' };
    return { message: 'All changes saved', tone: 'muted', icon: '✓' };
  }

  function sourceName(source: SkillGrantSource): string {
    return source.disambiguator ? `${source.label} (${source.disambiguator})` : source.label;
  }
</script>

{#snippet saveNotice()}
  {#if state.changeNotice === 'group-changed'}
    <p class="error" role="alert">The selected group changed. Review its current stored grants.</p>
  {:else if state.changeNotice === 'publication-changed'}
    <p class="error" role="alert">The published skills changed. Review the current skills before editing grants.</p>
  {:else if state.changeNotice === 'write-failed'}
    <p class="error" role="alert">Couldn’t save all skill changes. Review the stored grants before retrying.</p>
  {/if}
{/snippet}

<section class="skill-sources" aria-labelledby={id + '-title'}>
  <h3 id={id + '-title'}>Skill sources</h3>
  <p class="empty">Stored grants for last approved skills. A grant does not confirm runtime access.</p>

  {#if groupId === null}
    <p class="empty">No groups. <a href={resolve(accessPaths.groups)}>Register a group</a> to view stored grants.</p>
  {:else if state.view.kind === 'idle' || state.view.groupId !== groupId || state.view.kind === 'loading'}
    <DelayedSpinner active={true} label="Loading published skills" />
  {:else if state.view.kind === 'denied'}
    <p class="error" role="alert">Administrator access is required to view stored skill grants.</p>
  {:else if state.view.kind === 'unavailable'}
    <div>
      {@render saveNotice()}
      <p class="error" role="alert">Couldn’t load skills for this group.</p>
      <Button variant="secondary" onclick={state.retry}>Retry</Button>
    </div>
  {:else}
    {@const selectedGroupId = state.view.groupId}
    {@render saveNotice()}
    {#if state.view.sources.length > 0 && !state.canEdit}
      <p class="empty">Stored grants are read-only for this group.</p>
    {/if}
    <AdminRecordList --record-actions-width="10rem" items={state.view.sources} keyOf={(source: SkillGrantSource): string => source.id} label="Skill sources" recordHeading="Source" detailHeading="Configuration" emptyMessage="No published skills." busy={state.pending} striped>
      {#snippet identity(source: SkillGrantSource)}
        <SkillSourceIdentity name={source.label} reference={state.configurationFor(source.id)?.reference ?? source.disambiguator} />
      {/snippet}
      {#snippet detail(source: SkillGrantSource)}
        {@const configuration = state.configurationFor(source.id)}
        {#if configuration}<SkillSourceRevision revision={configuration.revision} />{/if}
      {/snippet}
      {#snippet actions(source: SkillGrantSource)}
        {@const expanded = state.expandedSourceId === source.id}
        {@const detailsId = `${id}-skills-${source.id}`}
        <div class="source-action">
          <span id={`${detailsId}-status`} class={['status', { assigned: source.grantedCount === source.skills.length }]}>
            {source.grantedCount} / {source.skills.length} stored grants
          </span>
          <Button variant={expanded ? 'primary' : 'secondary'} size="compact" type="button" aria-label={`Skills for ${sourceName(source)}`} aria-describedby={`${detailsId}-status`} aria-expanded={expanded} aria-controls={detailsId} onclick={() => state.toggleSourceExpansion(source.id)}>Skills</Button>
        </div>
      {/snippet}
      {#snippet expandedContent(source: SkillGrantSource)}
        {@const expanded = state.expandedSourceId === source.id}
        {@const detailsId = `${id}-skills-${source.id}`}
        <div class="skills-details" id={detailsId} hidden={!expanded}>
          {#if expanded}
            <ul class="skill-list" aria-label={`Last approved skills from ${sourceName(source)}`} role="list">
              {#each source.skills as skill (skill.name)}
                <li class="skill">
                  <div class="skill-copy">
                    <code>{skill.name}</code>
                    {#if skill.description}<p>{skill.description}</p>{/if}
                  </div>
                  {#if state.canEdit}
                    <AdminToggle
                      checked={state.accessFor(skill)}
                      disabled={state.pending}
                      ariaLabel={`Stored grant for ${skill.name} from ${sourceName(source)}`}
                      onchange={(event: Event): void => {
                        if (event.currentTarget instanceof HTMLInputElement) state.stageAccess(selectedGroupId, skill, event.currentTarget.checked);
                      }}
                    />
                  {:else}
                    <span class={['status', { assigned: skill.granted }]}>{skill.granted ? 'Stored grant' : 'No stored grant'}</span>
                  {/if}
                </li>
              {/each}
            </ul>
          {/if}
        </div>
      {/snippet}
    </AdminRecordList>
  {/if}
</section>

{#if state.view.kind === 'ready' && state.view.groupId === groupId && state.view.sources.length > 0 && state.canEdit}
  {@const feedback = saveFeedback()}
  <form class="permission-save" onsubmit={(event) => { event.preventDefault(); void state.save(); }}>
    <AdminSaveAction label="Save permissions" loadingLabel="Saving permissions..." loading={state.pending} disabled={!state.canSave} {...feedback} />
  </form>
{/if}

<style>
  .skill-sources { display: grid; gap: 1rem; }
  h3 { font-size: 0.9375rem; margin: 0; }
  ul { list-style: none; margin: 0; }
  .source-action { display: grid; gap: 0.25rem; justify-items: end; text-align: end; }
  .skills-details { min-width: 0; padding: 0 1.15rem 1rem; }
  .skill-list { background: var(--admin-soft); border: 1px solid var(--admin-border); border-radius: 9px; padding: 4px 14px; }
  .skill { display: flex; flex-wrap: wrap; align-items: flex-start; gap: 0.5rem 1rem; padding: 11px 0; }
  .skill + .skill { border-top: 1px solid var(--admin-border); }
  .skill-copy { flex: 1 1 12rem; min-width: 0; overflow-wrap: anywhere; }
  .skill-copy code { font: 0.8125rem var(--admin-mono); }
  .skill-copy p { color: var(--admin-muted); font-size: 0.75rem; margin: 0.25rem 0 0; white-space: pre-wrap; }
  .empty { color: var(--admin-muted); font-size: 0.875rem; margin: 0; }
  .status { background: var(--admin-panel); border: 1px solid var(--admin-border); border-radius: 4px; color: var(--admin-muted); font-size: 11px; font-weight: 600; padding: 2px 7px; }
  .assigned { background: var(--admin-success-bg); color: var(--admin-success-text); border-color: var(--admin-success-border); }
  .error { color: var(--admin-danger-text); }

  @container (max-width: 28.75rem) {
    .skills-details { padding-inline: 0.7rem; }
  }
</style>
