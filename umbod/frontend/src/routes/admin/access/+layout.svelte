<script lang="ts">
  import { page } from '$app/state';
  import AdminShell from '#lib/components/admin/AdminShell.svelte';
  import SubpageNavigation from '#lib/components/shared/workspace/SubpageNavigation.svelte';
  import { accessPaths, accessSection, accessSections } from '#lib/workspace/access-navigation.js';
  import type { LayoutProps } from './$types';

  let { data, children }: LayoutProps = $props();
</script>

<AdminShell activeItem="access" accountIdentity={data.accountIdentity ?? { kind: 'hidden' }} contentWidth="wide" navigationScope={accessPaths.groups}>
  <div class="admin-page">
    <header>
      <h1 class="admin-title" tabindex="-1">Access</h1>
      <SubpageNavigation links={accessSections} activeId={accessSection(page.url.pathname)} label="Access sections" />
    </header>
    {@render children()}
  </div>
</AdminShell>

<style>
  header { margin-bottom: 1.5rem; }
  .admin-title { margin-bottom: .9rem; }
</style>
