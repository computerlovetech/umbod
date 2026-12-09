<script lang="ts">
  import { resolve } from '$app/paths';
  import { accessPaths } from '#lib/workspace/access-navigation.js';
  import AdminPermissionRow from '../shared/AdminPermissionRow.svelte';
  import Button from '../shared/Button.svelte';
  import DelayedSpinner from '../shared/DelayedSpinner.svelte';
  import type { SkillGrantsState } from './skill-grants-state.svelte.js';

  let { state, groupId }: { state: SkillGrantsState; groupId: string | null } = $props();
  const id = $props.id();
</script>

<section class="skills" aria-labelledby={id + '-title'}>
  <h3 id={id + '-title'}>Skills</h3>
  <p class="empty">Read-only view of last approved skills. Stored grants don’t deliver skills through Umbod yet.</p>

  {#if groupId === null}
    <p class="empty">No groups. <a href={resolve(accessPaths.groups)}>Register a group</a> to view stored grants.</p>
  {:else if state.view.kind === 'idle' || state.view.groupId !== groupId || state.view.kind === 'loading'}
    <DelayedSpinner active={true} label="Loading published skills" />
  {:else if state.view.kind === 'denied'}
    <p class="error" role="alert">Administrator access is required to view stored skill grants.</p>
  {:else if state.view.kind === 'unavailable'}
    <div>
      <p class="error" role="alert">Couldn’t load skills for this group.</p>
      <Button variant="secondary" onclick={state.retry}>Retry</Button>
    </div>
  {:else if state.view.items.length === 0}
    <p class="empty">No published skills.</p>
  {:else}
    <ul class="skill-list" aria-label="Last approved skills" role="list">
      {#each state.view.items as skill (`${skill.source_id}:${skill.name}`)}
        <AdminPermissionRow name={skill.name} description={skill.description}>
          {#snippet actions()}
            <div class="assignment">
              <span class="source">{skill.source_label}{#if skill.showSourceId} <code>{skill.source_id}</code>{/if}</span>
              <span class={['status', { assigned: skill.granted }]}>{skill.granted ? 'Stored grant' : 'No stored grant'}</span>
            </div>
          {/snippet}
        </AdminPermissionRow>
      {/each}
    </ul>
  {/if}
</section>

<style>
  .skills { display: grid; gap: 1rem; }
  h3 { font-size: 0.9375rem; margin: 0; }
  .skill-list { list-style: none; margin: 0; padding: 0; }
  .assignment { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem; font-size: 0.875rem; }
  .source, .empty { color: var(--admin-muted); overflow-wrap: anywhere; }
  .empty { font-size: 0.875rem; margin: 0; }
  .status { border: 1px solid var(--admin-border); border-radius: var(--admin-radius); padding: 0.25rem 0.5rem; }
  .assigned { background: var(--admin-success-bg); color: var(--admin-success-text); border-color: var(--admin-success-border); }
  .error { color: var(--admin-danger-text); }
</style>
