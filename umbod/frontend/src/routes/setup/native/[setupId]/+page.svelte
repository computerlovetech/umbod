<script lang="ts">
  import { page } from '$app/state';
  import { connectorWorkspaceHref } from '#lib/admin/unified-connectors.js';
  import { nativeSetupId } from '#lib/admin/native-setup/domain.js';
  import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
  import NativeSetupPage from '#lib/components/connector-setup/NativeSetupPage.svelte';
  import { NativeSetupState } from '#lib/components/connector-setup/native-setup-state.svelte.js';

  const api = adminApi().nativeSetup;

  function openConnector(id: string): void {
    window.location.replace(connectorWorkspaceHref({ kind: 'native', id }, null));
  }
</script>

<svelte:head>
  <title>Finish connector setup</title>
  <meta name="referrer" content="strict-origin" />
  <meta name="robots" content="noindex, nofollow" />
</svelte:head>

{#key page.params.setupId}
  <NativeSetupPage state={new NativeSetupState(nativeSetupId.safeParse(page.params.setupId).data, api, openConnector)} />
{/key}
