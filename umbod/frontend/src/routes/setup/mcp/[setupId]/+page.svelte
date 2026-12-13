<script lang="ts">
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import { connectorSetupHref, connectorWorkspaceHref } from '#lib/admin/unified-connectors.js';
  import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
  import McpSetupReview from '#lib/components/connector-setup/McpSetupReview.svelte';
  import { McpSetupReviewState } from '#lib/components/connector-setup/mcp-setup-review-state.svelte.js';

  const api = adminApi().mcpSetup;

  function openConnector(id: string): void {
    window.location.replace(connectorWorkspaceHref({ kind: 'mcp', id }, null));
  }

  function configure(mcpSetupId: string): Promise<void> {
    return goto(connectorSetupHref('mcp', null), { replace: true, state: { openConnectorSetup: 'mcp', mcpSetupId } });
  }
</script>

<svelte:head>
  <title>Finish MCP connector setup</title>
  <meta name="referrer" content="strict-origin" />
  <meta name="robots" content="noindex, nofollow" />
</svelte:head>

{#key page.params.setupId}
  <McpSetupReview state={new McpSetupReviewState(page.params.setupId ?? '', api, openConnector, configure)} />
{/key}
