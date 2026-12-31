<script lang="ts">
  import Layout from '../../../../routes/admin/access/permissions/+layout.svelte';
  import Exposure from '../../../../routes/admin/access/permissions/tool-exposure/+page.svelte';
  import Filesystem from '../../../../routes/admin/access/permissions/filesystem/+page.svelte';
  import Skills from '../../../../routes/admin/access/permissions/skills/+page.svelte';
  import Connectors from '../../../../routes/admin/access/permissions/connectors/+page.svelte';
  import { resolveWorkspaceSession } from '#lib/workspace/session-presentation.js';
  import { page } from '$app/state';

  import type { PermissionPickers } from './target-pickers.js';

  let { account, mode, permissionPickers }: {
    account: string; mode: 'configured' | 'local'; permissionPickers: PermissionPickers;
  } = $props();
</script>

<Layout data={{
  permissionPickers,
  accountIdentity: { kind: 'visible', name: 'Owner', email: null, picture: null, hiddenValues: { id: account } },
  sessionPresentation: resolveWorkspaceSession(mode)
}}>
  {#if page.url.pathname.endsWith('/skills')}
    <Skills />
  {:else if page.url.pathname.endsWith('/filesystem')}
    <Filesystem />
  {:else if page.url.pathname.endsWith('/tool-exposure')}
    <Exposure />
  {:else}
    <Connectors />
  {/if}
</Layout>
