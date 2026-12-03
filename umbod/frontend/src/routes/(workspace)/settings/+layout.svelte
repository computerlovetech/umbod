<script lang="ts">
  import { page } from '$app/state';
  import SettingsFrame from '#lib/components/settings/SettingsFrame.svelte';
  import PageContainer from '#lib/components/shared/workspace/PageContainer.svelte';
  import type { LayoutProps } from './$types';

  let { children, data }: LayoutProps = $props();
  const settings = $derived(data.sessionPresentation.settings);
</script>

{#if settings.kind === 'direct'}
  <PageContainer>
    {#snippet identity()}<h1 class="admin-title">{settings.title}</h1>{/snippet}
    {@render children()}
  </PageContainer>
{:else}
  <SettingsFrame title={settings.title} currentPage={page.route.id === '/(workspace)/settings/tokens' ? 'tokens' : 'profile'}>
    {@render children()}
  </SettingsFrame>
{/if}
