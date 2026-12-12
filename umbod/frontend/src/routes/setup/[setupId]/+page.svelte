<script lang="ts">
  import { page } from '$app/state';
  import { connectorWorkspaceHref } from '#lib/admin/unified-connectors.js';
  import { httpSetupIdSchema } from '#lib/admin/portable-connectors/domain/http-setup.js';
  import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
  import ConnectorSetupPage from '#lib/components/connector-setup/ConnectorSetupPage.svelte';
  import { HttpSetupState } from '#lib/components/connector-setup/http-setup-state.svelte.js';

  const api = adminApi().httpSetup;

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
  <ConnectorSetupPage state={new HttpSetupState(httpSetupIdSchema.safeParse(page.params.setupId).data, api, openConnector)} />
{/key}
