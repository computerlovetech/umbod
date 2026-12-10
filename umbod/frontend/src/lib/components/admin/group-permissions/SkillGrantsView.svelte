<script lang="ts">
  import { resolve } from '$app/paths';
  import { accessPaths } from '#lib/workspace/access-navigation.js';
  import ConnectorIcon from '../connectors/ConnectorIcon.svelte';
  import AdminPermissionRow from '../shared/AdminPermissionRow.svelte';
  import AdminToggle from '../shared/AdminToggle.svelte';
  import Button from '../shared/Button.svelte';
  import DelayedSpinner from '../shared/DelayedSpinner.svelte';
  import type { SkillGrantsState } from './skill-grants-state.svelte.js';

  let { state, groupId }: { state: SkillGrantsState; groupId: string | null } = $props();
  const id = $props.id();
</script>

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
      {#if state.changeNotice === 'group-changed'}
        <p class="error" role="alert">The selected group changed.</p>
      {/if}
      <p class="error" role="alert">Couldn’t load skills for this group.</p>
      <Button variant="secondary" onclick={state.retry}>Retry</Button>
    </div>
  {:else}
    {@const selectedGroupId = state.view.groupId}
    {#if state.changeNotice === 'group-changed'}
      <p class="error" role="alert">The selected group changed. Review its current stored grants.</p>
    {:else if state.changeNotice === 'publication-changed'}
      <p class="error" role="alert">The published skills changed. Review the current skills before editing grants.</p>
    {:else if state.changeNotice === 'write-failed'}
      <p class="error" role="alert">Couldn’t update the stored skill grant.</p>
    {/if}
    {#if state.pending}
      <p class="empty" role="status">Updating stored grants…</p>
    {/if}
    {#if state.view.sources.length === 0}
      <p class="empty">No published skills.</p>
    {:else if !state.canEdit}
      <p class="empty">Stored grants are read-only for this group.</p>
    {/if}
    <ul class="source-list" aria-labelledby={id + '-title'} aria-busy={state.pending} role="list">
      {#each state.view.sources as source (source.id)}
        {@const expanded = state.expandedSourceId === source.id}
        {@const detailsId = `${id}-skills-${source.id}`}
        {@const sourceName = source.disambiguator ? `${source.label} (${source.disambiguator})` : source.label}
        <AdminPermissionRow name={source.label} description={source.disambiguator}>
          {#snippet icon()}
            <ConnectorIcon label={source.label} />
          {/snippet}
          {#snippet actions()}
            <div class="source-action">
              <span id={`${detailsId}-status`} class={['status', { assigned: source.grantedCount === source.skills.length }]}>
                {source.grantedCount} / {source.skills.length} stored grants
              </span>
              <Button variant={expanded ? 'primary' : 'secondary'} size="compact" type="button" aria-label={`Skills for ${sourceName}`} aria-describedby={`${detailsId}-status`} aria-expanded={expanded} aria-controls={detailsId} onclick={() => state.toggleSourceExpansion(source.id)}>Skills</Button>
            </div>
          {/snippet}
          {#snippet details()}
            <div class="skills-details" id={detailsId} hidden={!expanded}>
              {#if expanded}
                <ul class="skill-list" aria-label={`Last approved skills from ${sourceName}`} role="list">
                  {#each source.skills as skill (skill.name)}
                    <li class="skill">
                      <div class="skill-copy">
                        <code>{skill.name}</code>
                        {#if skill.description}<p>{skill.description}</p>{/if}
                      </div>
                      {#if state.canEdit}
                        <AdminToggle
                          checked={skill.granted}
                          disabled={state.pending}
                          ariaLabel={`Stored grant for ${skill.name} from ${sourceName}`}
                          onchange={(event: Event): void => {
                            if (event.currentTarget instanceof HTMLInputElement) event.currentTarget.checked = skill.granted;
                            void state.change(selectedGroupId, skill);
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
        </AdminPermissionRow>
      {/each}
    </ul>
  {/if}
</section>

<style>
  .skill-sources { display: grid; gap: 1rem; }
  h3 { font-size: 0.9375rem; margin: 0; }
  ul { list-style: none; margin: 0; }
  .source-list { padding: 0; }
  .source-action { display: grid; gap: 0.25rem; justify-items: start; }
  .skills-details { min-width: 0; padding: 2px 0 16px 39px; }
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

  @media (max-width: 820px) {
    .skills-details { padding-left: 0; }
  }
</style>
