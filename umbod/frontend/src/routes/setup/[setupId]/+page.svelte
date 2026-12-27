<script lang="ts">
  import { page } from '$app/state';
  import { connectorWorkspaceHref } from '#lib/admin/unified-connectors.js';
  import { sdkSetupIdSchema } from '#lib/admin/sdk-connectors/domain/sdk-setup.js';
  import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
  import ConnectorSetupPage from '#lib/components/connector-setup/ConnectorSetupPage.svelte';
  import { SdkSetupState } from '#lib/components/connector-setup/sdk-setup-state.svelte.js';

  const api = adminApi().sdkSetup;

  function openConnector(id: string): void {
    window.location.replace(connectorWorkspaceHref({ kind: 'sdk', id }, null));
  }
</script>

<svelte:head>
  <title>Finish connector setup</title>
  <meta name="referrer" content="strict-origin" />
  <meta name="robots" content="noindex, nofollow" />
</svelte:head>

{#key page.params.setupId}
  <ConnectorSetupPage state={new SdkSetupState(sdkSetupIdSchema.safeParse(page.params.setupId).data, api, openConnector)} />
{/key}
