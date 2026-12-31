<script lang="ts">
  import { resolveWorkspaceHref } from '#lib/workspace/navigation.js';
  import { saveFeedback } from './permission-presentation.js';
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

  let { state, targetId }: { state: SkillGrantsState; targetId: string | null } = $props();
  const id = $props.id();

  function sourceName(source: SkillGrantSource): string {
    return source.disambiguator ? `${source.label} (${source.disambiguator})` : source.label;
  }
</script>

{#snippet saveNotice()}
  {#if state.changeNotice === 'conflict'}
    <div role="alert" class="error">
      <p>Skill permissions or memberships changed. Reload to discard this draft and review current access.</p>
      <Button variant="secondary" onclick={state.reload}>Reload permissions</Button>
    </div>
  {:else if state.groupChanged}
    <p class="error" role="alert">{state.changeNotice === 'saved-group-changed' ? 'Skill permissions were saved. ' : ''}The selected group changed. Reload the page and select it again.</p>
  {:else if state.changeNotice === 'refresh-failed'}
    <p class="error" role="alert">Skill permissions were saved, but could not be refreshed.</p>
  {:else if state.changeNotice === 'publication-changed'}
    <p class="error" role="alert">The published skills changed. Review the current skills before editing grants.</p>
  {:else if state.changeNotice === 'write-failed'}
    <p class="error" role="alert">Couldn’t save all skill changes. Review the stored grants before retrying.</p>
  {/if}
{/snippet}

<section class="skill-sources" aria-labelledby={id + '-title'}>
  <h3 id={id + '-title'}>Skill sources</h3>
  {#if state.gated}
    <div class="skill">
      <div class="skill-copy">
        <strong>Enable Skills</strong>
        <p id={id + '-gate'}>Includes direct grants and grants from current and future group memberships. Disabling Skills keeps the assignments.</p>
      </div>
      {#if state.canEdit}
        <AdminToggle checked={state.enabled} ariaLabel="Enable Skills" ariaDescribedBy={id + '-gate'} disabled={state.locked}
          onchange={(event: Event): void => {
            if (event.currentTarget instanceof HTMLInputElement) state.setEnabled(event.currentTarget.checked);
          }} />
      {:else}
        <span class="status">{state.enabled ? 'Enabled' : 'Disabled'}</span>
      {/if}
    </div>
  {:else if !state.managed}
    <p class="empty">Stored grants for last approved skills. A grant does not confirm runtime access.</p>
  {/if}

  {#if targetId === null}
    <p class="empty">No groups. <a href={resolveWorkspaceHref(accessPaths.groups)}>Register a group</a> to view stored grants.</p>
  {:else if state.view.kind === 'idle' || state.view.targetId !== targetId || state.view.kind === 'loading'}
    <DelayedSpinner active={true} label="Loading published skills" />
  {:else if state.view.kind === 'denied'}
    {@render saveNotice()}
    <p class="error" role="alert">Administrator access is required to view stored skill grants.</p>
  {:else if state.view.kind === 'unavailable'}
    <div>
      {@render saveNotice()}
      {#if !state.groupChanged}
        <p class="error" role="alert">Couldn’t load skills for this selection.</p>
        <Button variant="secondary" onclick={state.retry}>Retry</Button>
      {/if}
    </div>
  {:else}
    {@const selectedId = state.view.targetId}
    {@render saveNotice()}
    {#if (state.gated || state.view.sources.length > 0) && !state.canEdit}
      <p class="empty">Stored grants are read-only.</p>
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
            {source.grantedCount} / {source.skills.length} {state.managed ? 'direct grants' : 'stored grants'}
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
                    {#if state.managed}
                      <p id={detailsId + '-' + skill.name}>{state.statusFor(skill)}</p>
                    {/if}
                  </div>
                  {#if state.canEdit}
                    <AdminToggle
                      checked={state.accessFor(skill)}
                      disabled={state.locked}
                      ariaLabel={`${state.managed ? 'Direct' : 'Stored'} grant for ${skill.name} from ${sourceName(source)}`}
                      {...(state.managed ? { ariaDescribedBy: detailsId + '-' + skill.name } : {})}
                      onchange={(event: Event): void => {
                        if (event.currentTarget instanceof HTMLInputElement) state.stageAccess(selectedId, skill, event.currentTarget.checked);
                      }}
                    />
                  {:else}
                    <span class={['status', { assigned: skill.granted }]}>
                      {#if state.managed}{skill.granted ? 'Direct grant' : 'No direct grant'}
                      {:else}{skill.granted ? 'Stored grant' : 'No stored grant'}{/if}
                    </span>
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

{#if state.view.kind === 'ready' && state.view.targetId === targetId && (state.gated || state.view.sources.length > 0) && state.canEdit}
  {@const failure = state.changeNotice === 'write-failed' ? 'Couldn’t save all changes' : null}
  <form class="permission-save" onsubmit={(event) => { event.preventDefault(); void state.save(); }}>
    {#if state.hasUnsavedChanges}
      <Button type="button" variant="quiet" disabled={state.pending} onclick={state.discardDraft}>Discard</Button>
    {/if}
    <AdminSaveAction label="Save permissions" loadingLabel="Saving permissions..." loading={state.pending} disabled={!state.canSave}
      {...saveFeedback(state.pending, state.hasUnsavedChanges, failure)} />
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
