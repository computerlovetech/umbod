<script lang="ts">
  import { page } from '$app/state';
  import type { LayoutProps } from './$types';
  import { afterNavigate, beforeNavigate, onNavigate } from '$app/navigation';
  import { WorkspaceNavigationHistory } from '#lib/workspace/navigation-history.svelte.js';
  import { provideWorkspaceNavigationHistory } from '#lib/workspace/navigation-history-context.js';
  import { SidebarPreference, provideSidebarPreference } from '#lib/workspace/sidebar-preference.svelte.js';
  import { operationState } from '#lib/admin/operations/operation-state.svelte.js';
  import { suppressesApplicationHeader } from '#lib/workspace/navigation.js';
  import { provideWorkspaceSession } from '#lib/workspace/workspace-session-context.js';
  import { configuredWorkspaceSession } from '#lib/workspace/session-presentation.js';
  import LocalModeControl from '#lib/components/workspace/LocalModeControl.svelte';
  import { ToastProvider } from '#lib/components/feedback/index.js';
  import IdentityObservation from '#lib/components/identity-directory/IdentityObservation.svelte';
  import AppHeader from '#lib/components/header/AppHeader.svelte';
  import '../app.css';
  import '#lib/styles/admin.css';

  let { children, data }: Pick<LayoutProps, 'children' | 'data'> = $props();
  const sessionPresentation = $derived(data.sessionPresentation ?? configuredWorkspaceSession);
  provideWorkspaceSession({
    presentation: () => sessionPresentation,
    accountContent: () => sessionPresentation.accountArea === 'local-control' ? localAccount : undefined
  });

  function hasSuccessfulRoute(): boolean {
    return page.error === null && page.status < 400 && page.route.id !== null;
  }

  const navigationHistory = new WorkspaceNavigationHistory(new URL(page.url.href), hasSuccessfulRoute());
  provideWorkspaceNavigationHistory(navigationHistory);
  provideSidebarPreference(new SidebarPreference());

  beforeNavigate(({ from, to, shallow }) => {
    if (!shallow) navigationHistory.startNavigation(from?.url ?? null, to?.route.id ? to.url : null, hasSuccessfulRoute());
  });
  onNavigate(({ shallow, complete }) => {
    if (shallow) navigationHistory.noteShallowNavigation(complete);
  });
  afterNavigate(({ shallow }) => {
    if (shallow) return;
    navigationHistory.completeNavigation(new URL(page.url.href), hasSuccessfulRoute());
    operationState.resetForPath(`${page.url.pathname}${page.url.search}`);
  });
</script>

{#snippet localAccount(compact: boolean)}
  <LocalModeControl {compact} />
{/snippet}

<IdentityObservation />

<ToastProvider>
  {#if !suppressesApplicationHeader(page.route.id, page.url.pathname)}
    <AppHeader accountIdentity={data.accountIdentity} />
  {/if}

  <main>
    {@render children()}
  </main>
</ToastProvider>
