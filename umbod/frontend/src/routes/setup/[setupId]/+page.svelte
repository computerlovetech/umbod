<script lang="ts">
  import { page } from '$app/state';
  import { connectorWorkspaceHref } from '#lib/admin/unified-connectors.js';
  import { portableSetupIdSchema } from '#lib/admin/portable-connectors/domain/portable-setup.js';
  import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
  import ConnectorSetupPage from '#lib/components/connector-setup/ConnectorSetupPage.svelte';
  import { PortableSetupState } from '#lib/components/connector-setup/portable-setup-state.svelte.js';

  const api = adminApi().portableSetup;

  function openConnector(id: string): void {
    window.location.replace(connectorWorkspaceHref({ kind: 'portable', id }, null));
  }
</script>

<svelte:head>
  <title>Finish connector setup</title>
  <meta name="referrer" content="strict-origin" />
  <meta name="robots" content="noindex, nofollow" />
</svelte:head>

{#key page.params.setupId}
  <ConnectorSetupPage state={new PortableSetupState(portableSetupIdSchema.safeParse(page.params.setupId).data, api, openConnector)} />
{/key}
