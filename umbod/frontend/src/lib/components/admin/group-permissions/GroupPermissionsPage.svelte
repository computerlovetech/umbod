<script lang="ts">
  import { categoryLinks, type TargetPicker } from './target-pickers.js';
  import type { Snippet } from 'svelte';
  import type { GroupPermissionsTab } from '#lib/workspace/access-navigation.js';
  import SubpageContainer from '#lib/components/shared/workspace/SubpageContainer.svelte';
  import SubpageNavigation from '#lib/components/shared/workspace/SubpageNavigation.svelte';

  let { activeTab, picker, targetId = null, description, actions, children }: {
    activeTab: GroupPermissionsTab;
    picker: TargetPicker;
    targetId?: string | null;
    description: string;
    actions?: Snippet;
    children: Snippet;
  } = $props();
</script>

<section class="permission-page" aria-labelledby="group-permissions-title">
  <SubpageContainer title="Permissions" headingId="group-permissions-title" headingLevel={2} lede={description} {actions}>
    {#snippet navigation()}
      <SubpageNavigation links={categoryLinks(picker, targetId)} activeId={activeTab} label={picker.label + ' permission type'} />
    {/snippet}
    {@render children()}
  </SubpageContainer>
</section>

<style>
  .permission-page :global(.permission-block > h3) { color: var(--admin-muted); font-family: var(--admin-mono); font-size: 12px; font-weight: 500; letter-spacing: 0.5px; margin: 0 0 4px; text-transform: uppercase; }
  .permission-page :global(.permission-block > p) { color: var(--admin-muted); font-size: 13px; line-height: 1.55; margin: 0 0 12px; }
  .permission-page :global(.permission-save) { display: flex; flex-wrap: wrap; gap: 10px; justify-content: flex-end; margin-top: 24px; }
  .permission-page :global(.permission-notice) { margin: 0 0 20px; }
</style>
