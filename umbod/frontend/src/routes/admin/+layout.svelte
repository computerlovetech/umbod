<script lang="ts">
  import { page } from '$app/state';
  import AdminShell from '#lib/components/admin/AdminShell.svelte';
  import { adminShellPresentation } from './admin-shell-presentation';
  import type { LayoutProps } from './$types';

  let { data, children }: LayoutProps = $props();
  const presentation = $derived(adminShellPresentation(page.url.pathname));
</script>

<AdminShell {...presentation} contentWidth="wide" accountIdentity={data.accountIdentity} pathname={page.url.pathname}>
  {@render children()}
</AdminShell>
