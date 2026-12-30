<script lang="ts">
  import { onMount, onDestroy } from 'svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import { browserTransport, navigateToSignIn } from '#lib/admin/infrastructure/transport.js';
  import PeriodActions from './activity/PeriodActions.svelte';
  import DashboardFrame from './DashboardFrame.svelte';
  import Activity from '#lib/components/dashboard/activity/Activity.svelte';
  import { DashboardActivityState } from '#lib/dashboard/state/dashboard-activity-state.svelte.js';
  import type { ActivityApi, ActivityScope } from '#lib/dashboard/activity/domain/activity-api.js';
  import { createActivityApi } from '#lib/dashboard/activity/infrastructure/activity-api.js';
  import { useWorkspace } from '#lib/workspace/workspace-context.js';

  let {
    createApi = (scope: ActivityScope): ActivityApi => createActivityApi(browserTransport(), scope),
    signIn = navigateToSignIn
  }: {
    createApi?: (scope: ActivityScope) => ActivityApi;
    signIn?: () => void;
  } = $props();

  const workspace = useWorkspace();

  function createState(): DashboardActivityState {
    return new DashboardActivityState(createApi, workspace);
  }

  const dashboard = createState();
  const access = $derived(workspace.access.adminAccess === 'sign-in' ? 'sign-in' : dashboard.activity?.access);
  const activity = $derived(access === 'allowed' ? dashboard.activity : undefined);
  onDestroy(workspace.registerDisposal(dashboard.dispose));
  $effect.pre(dashboard.observeAccount);

  onMount((): (() => void) => {
    dashboard.start(document.visibilityState === 'visible');
    return dashboard.dispose;
  });

  function observeFocus(): void {
    if (document.visibilityState === 'visible' && !dashboard.checking && !workspace.personalChecking) void dashboard.revalidate();
  }

  function handleSignIn(): void {
    dashboard.dispose();
    signIn();
  }
</script>

<svelte:head><title>Dashboard · Umbod</title></svelte:head>
<svelte:window onfocus={observeFocus} />
<svelte:document onvisibilitychange={() => dashboard.observeVisibility(document.visibilityState === 'visible')} />

<DashboardFrame activeId="activity">
  {#snippet actions()}
    {#if dashboard.canSelectScope}
      <div class="activity-period">
        <div class="switch" role="group" aria-label="Activity scope">
          <Button variant="unstyled" aria-pressed={dashboard.scope === 'me'} onclick={() => dashboard.selectScope('me')}>My activity</Button>
          <Button variant="unstyled" aria-pressed={dashboard.scope === 'admin'} onclick={() => dashboard.selectScope('admin')}>All users</Button>
        </div>
      </div>
    {/if}
    {#if activity}<PeriodActions state={activity} />{/if}
  {/snippet}
  {#if access === 'sign-in'}
    <p class="admin-message" role="status">Sign in to view your activity.</p>
    <Button onclick={handleSignIn}>Sign in</Button>
  {:else if access === 'forbidden'}
    <p class="admin-message" role="alert">Access to activity is unavailable.</p>
    <Button onclick={dashboard.revalidate}>Try again</Button>
  {:else if activity}
    <Activity state={activity} />
  {:else if dashboard.checking || workspace.personalChecking}
    <p class="admin-message" role="status">Loading activity…</p>
  {:else if workspace.personalUnavailable}
    <p class="admin-message" role="alert">Could not load your account.</p>
    <Button onclick={dashboard.revalidate}>Try again</Button>
  {:else}
    <p class="admin-message" role="status">A verified account is required to view your activity.</p>
  {/if}
</DashboardFrame>
