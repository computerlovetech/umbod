<script lang="ts">
  import { page } from '$app/state';
  import Button from '#lib/components/admin/shared/Button.svelte';
  import { navigateToSignIn } from '#lib/admin/infrastructure/transport.js';
  import { logoutNavigation, type LogoutNavigation } from '#lib/admin/infrastructure/logout.js';
  import { useWorkspaceSession } from '#lib/workspace/workspace-session-context.js';

  let { logout = logoutNavigation }: { logout?: LogoutNavigation } = $props();
  let loggingOut = $state(false);
  const session = useWorkspaceSession();

  async function handleLogout(): Promise<void> {
    if (loggingOut) return;
    loggingOut = true;
    await logout.logout();
  }

  const accessDenied = $derived(page.status === 401 || page.status === 403);
  const recovery = $derived(session.presentation().accountRecovery);
  const message = $derived.by((): string => {
    if (!accessDenied) return 'This page could not be loaded. Please try again later.';
    if (recovery.kind === 'unavailable') return recovery.pageMessage;
    return page.status === 401
      ? 'Your sign-in was not accepted by the API. Sign in again or contact your administrator.'
      : 'You do not have permission to access this administration area. Contact your administrator.';
  });
</script>

<svelte:head>
  <title>{accessDenied ? 'Access denied' : 'Page unavailable'}</title>
</svelte:head>

<section class="error-page admin-page" aria-labelledby="error-heading">
  <h1 id="error-heading" class="admin-title">{accessDenied ? 'Access denied' : 'Page unavailable'}</h1>
  <p class="admin-lede">{message}</p>
  {#if accessDenied && recovery.kind === 'sign-in'}
    <div class="error-actions">
      {#if page.status === 401}
        <Button onclick={navigateToSignIn}>Sign in again</Button>
      {/if}
      <Button variant="secondary" disabled={loggingOut} onclick={handleLogout}>Log out</Button>
    </div>
  {/if}
</section>

<style>
  .error-page { max-width: 42rem; margin: 0 auto; padding: 64px 24px; }
  .error-actions { display: flex; flex-wrap: wrap; gap: 12px; margin-top: 24px; }
</style>
