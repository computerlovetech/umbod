<script lang="ts">
  import RootLayout from '../../../routes/+layout.svelte';
  import WorkspaceLayout from '../../../routes/(workspace)/+layout.svelte';
  import type { WorkspaceRoute } from './workspace-route.test-support.svelte';
  import { resolveWorkspaceSession } from '#lib/workspace/session-presentation.js';
  import AdminShell from '#lib/components/admin/AdminShell.svelte';

  let { route, mode, administration = false, filesystemEnabled = true }: { route: WorkspaceRoute; mode?: 'local' | 'configured'; administration?: boolean; filesystemEnabled?: boolean } = $props();
  const data = $derived({ sessionPresentation: resolveWorkspaceSession(mode), filesystemEnabled, accountIdentity: { kind: 'hidden' as const } });
</script>

<RootLayout {data}>
  {#if administration}
    <AdminShell activeItem="connectors" accountIdentity={{ kind: 'visible', name: 'Local owner', email: 'local@umbod.invalid', picture: null, hiddenValues: { id: 'existing-owner' } }}>
      <h1>Administration</h1>
    </AdminShell>
  {:else if route.inWorkspace}
    <WorkspaceLayout {data} params={{}}>
      {#key route.pathname}
        <h1>{route.pathname}</h1>
      {/key}
    </WorkspaceLayout>
  {:else}
    <h1>Outside workspace</h1>
  {/if}
</RootLayout>
