<script lang="ts">
  import { onMount } from 'svelte';
  import { useWorkspace } from '#lib/workspace/workspace-context.js';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import DashboardFrame from '../dashboard/DashboardFrame.svelte';
  import ReportSession from './ReportSession.svelte';

  let { reportId }: { reportId: string | null } = $props();
  const workspace = useWorkspace();

  function observeVisibility(): void {
    if (document.visibilityState !== 'visible') workspace.suspendPersonal();
    else if (workspace.isPersonalSuspended || workspace.access.adminAccess !== 'checking') void workspace.refreshPersonal();
  }

  onMount(observeVisibility);
</script>

<svelte:document onvisibilitychange={observeVisibility} />
<svelte:window onfocus={() => {
  if (document.visibilityState === 'visible' && !workspace.personalChecking) void workspace.refreshPersonal();
}} />

<DashboardFrame activeId="behaviour">
  {#if workspace.personalChecking}
    <p class="admin-message" role="status">Loading reports…</p>
  {:else if workspace.personalUnavailable}
    <p class="admin-message" role="alert">Could not load your account.</p>
    <Button onclick={workspace.refreshPersonal}>Try again</Button>
  {:else if !workspace.verifiedPersonalIdentityKey}
    <p class="admin-message" role="status">Sign in to view your reports.</p>
  {/if}
  {#if workspace.access.accountIdentity.kind === 'visible'}
    {#key JSON.stringify([workspace.access.identitySourceVersion, workspace.access.accountIdentity.hiddenValues.id, workspace.access.adminAccess])}
      <ReportSession {reportId} />
    {/key}
  {/if}
</DashboardFrame>
