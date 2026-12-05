<script lang="ts">
  import { page } from '$app/state';
  import SubpageContainer from '#lib/components/shared/workspace/SubpageContainer.svelte';
  import SubpageNavigation from '#lib/components/shared/workspace/SubpageNavigation.svelte';
  import { filesystemEnabled } from '#lib/admin/infrastructure/public-configuration.js';
  import { accessPaths, accessSection, availableAccessSections } from '#lib/workspace/access-navigation.js';
  import { matchedPathname } from '#lib/workspace/navigation.js';
  import type { LayoutProps } from './$types';

  let { children, data }: LayoutProps = $props();
  const pathname = $derived(matchedPathname(page.url.pathname));
  const activeSection = $derived(accessSection(pathname));
</script>

<SubpageContainer title="Access" --subpage-heading-gap=".9rem">
  {#snippet navigation()}
    <SubpageNavigation links={availableAccessSections(filesystemEnabled(data))} activeId={activeSection} current={activeSection === 'permissions' && pathname !== accessPaths.connectors ? 'location' : 'page'} label="Access sections" />
  {/snippet}
  {@render children()}
</SubpageContainer>
