<script lang="ts">
  import { accessPaths } from '#lib/workspace/access-navigation.js';
  import type { Snippet } from 'svelte';
  import SplitWorkspace from '#lib/components/patterns/workspace/SplitWorkspace.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import TextField from '#lib/components/shared/TextField.svelte';
  import GroupPermissionsGroupList from './GroupPermissionsGroupList.svelte';
  import GroupPermissionsGroupHeader from './GroupPermissionsGroupHeader.svelte';
  import { getGroupPermissionsWorkspace } from './group-permissions-context.js';
  import { eligibleTab, type TargetPicker } from './target-pickers.js';
  import { resolveWorkspaceHref, type WorkspaceHref } from '#lib/workspace/navigation.js';
  import DelayedSpinner from '#lib/components/primitives/loading/DelayedSpinner.svelte';

  let { picker, children }: { picker: TargetPicker; children: Snippet } = $props();
  const workspace = getGroupPermissionsWorkspace();
  const searchId = $props.id();
</script>

{#snippet management(href: WorkspaceHref | undefined)}
  {#if href}<a href={resolveWorkspaceHref(href)}>Manage {picker.heading.toLowerCase()}</a>{/if}
{/snippet}

<SplitWorkspace ariaLabel={picker.label + ' permissions workspace'} sidebarLabel={picker.heading} sidebarHeading={picker.heading} detailLabel="Permission editor">
  {#snippet sidebar()}
    {@const { route, entries, target } = workspace}
    {@const tab = route.activeTab}
    {@const search = workspace.managed?.search}
    <div class="subject-heading">
      <div class="modes">
        {#each route.pickers().available as mode (mode.kind)}
          {@const active = mode.kind === picker.kind}
          <a aria-current={active ? 'true' : undefined}
            href={resolveWorkspaceHref(mode.href(eligibleTab(mode, tab), active ? workspace.targetId : null))}>{mode.heading}</a>
        {/each}
      </div>
      <strong>{entries.length}{search?.hasMore ? '+' : ''}</strong>
    </div>
    {#if search}
      <div class="search">
        <TextField id={searchId} label={'Search ' + picker.heading.toLowerCase()} value={search.query}
          maxlength={1000} autocomplete="off" oninput={(event: Event): void => {
            if (event.currentTarget instanceof HTMLInputElement) void search.search(event.currentTarget.value);
          }} />
        {#if search.loading}
          <DelayedSpinner active label={'Searching ' + picker.heading.toLowerCase()} />
        {:else if search.failed}
          <div role="alert">Search unavailable. <Button onclick={() => search.search(search.query)}>Retry search</Button></div>
        {:else if !entries.length}
          <span role="status">No {picker.heading.toLowerCase()} found.</span>
        {:else if search.hasMore}
          <span role="status">More matches available.</span>
        {/if}
      </div>
    {/if}
    <GroupPermissionsGroupList groups={entries} selectedGroupId={target?.id ?? null} onselect={workspace.select} disabled={workspace.busy} />
  {/snippet}
  {#snippet detail()}
    {@const { target, managed } = workspace}
    {#if target}
      <GroupPermissionsGroupHeader identityLabel={picker.label}
        groupId={target.id} label={target.label} description={target.description === target.id ? '' : target.description} />
    {/if}
    {#if workspace.invalid}
      <p role="alert">This permission target is unavailable.</p>
    {:else if !workspace.group && !managed}
      <p>No groups. <a href={resolveWorkspaceHref(accessPaths.groups)}>Register a group</a></p>
    {:else if managed && managed.status !== 'ready'}
      {#if managed.status === 'failed'}
        <div class="selection-warning" role="alert">
          <p>{managed.issue}</p>
          <Button onclick={managed.retry}>Retry</Button>
          {@render management(managed.picker.management)}
        </div>
      {:else if managed.status === 'empty'}
        <p>No {picker.heading.toLowerCase()} yet. {@render management(managed.picker.management)}</p>
      {:else if managed.status === 'choose'}
        <p>Select a {picker.label.toLowerCase()}.</p>
      {:else}
        <DelayedSpinner active label={'Loading ' + picker.heading.toLowerCase()} />
      {/if}
    {:else}
      {@render children()}
    {/if}
  {/snippet}
</SplitWorkspace>

<style>
  :global(.admin-split-workspace__sidebar-heading):has(+ .subject-heading) { display: none; }
  .subject-heading { display: flex; align-items: center; justify-content: space-between; padding: 14px 16px; }
  .modes, strong { background: var(--admin-panel); border: 1px solid var(--admin-border); color: var(--admin-muted); }
  strong { font: 11px var(--admin-mono); border-radius: 999px; padding: 1px 7px; }
  .search { display: grid; gap: 8px; padding: 0 16px 14px; font-size: 13px; color: var(--admin-muted); }
  .modes { display: flex; flex-wrap: wrap; border-radius: 7px; padding: 2px; }
  .modes a { color: inherit; font-size: 12px; font-weight: 600; padding: 4px 11px; border-radius: 5px; text-decoration: none; }
  .modes a[aria-current] { background: var(--admin-accent-soft); color: var(--admin-accent); }
  .modes a:hover { color: var(--admin-accent); }
  .selection-warning { background: var(--admin-warning-bg); border: 1px solid var(--admin-warning-border); border-radius: var(--admin-radius); color: var(--admin-warning-text); font-size: 13px; margin-bottom: 18px; padding: 14px 16px; }
  .selection-warning p { margin: 0 0 12px; }
</style>
