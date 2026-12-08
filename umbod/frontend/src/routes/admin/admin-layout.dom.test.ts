import { createRawSnippet, mount, tick, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
import { configuredWorkspaceSession } from '#lib/workspace/session-presentation.js';
import { WorkspaceNavigationHistory } from '#lib/workspace/navigation-history.svelte.js';
import { workspaceNavigationHistoryKey } from '#lib/workspace/navigation-history-context.js';
import AdminLayout from './+layout.svelte';

const { route, pending } = vi.hoisted(() => ({
  route: { url: new URL('https://umbod.test/admin/connectors') },
  pending: { url: new URL('https://umbod.test'), complete: Promise.resolve() }
}));
vi.mock('$app/state', async () => {
  const { SvelteURL } = await import('svelte/reactivity');
  route.url = new SvelteURL(route.url.href);
  pending.url = new SvelteURL(pending.url.href);
  return {
    page: route,
    navigating: {
      get from(): typeof route { return route; },
      get to(): { url: URL } | null { return pending.url.pathname === '/' ? null : pending; },
      get complete(): Promise<void> { return pending.complete; }
    }
  };
});

let layout: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  if (layout) await unmount(layout);
  layout = undefined;
  document.body.replaceChildren();
  route.url.pathname = '/admin/connectors';
  pending.url.pathname = '/';
  pending.complete = Promise.resolve();
});

async function mountLayout(history = new WorkspaceNavigationHistory(route.url, true)): Promise<void> {
  layout = mount(AdminLayout, {
    target: document.body,
    context: new Map([[workspaceNavigationHistoryKey, history]]),
    props: {
      children: createRawSnippet(() => ({ render: (): string => '<h1>Section content</h1>' })),
      data: { accountIdentity: { kind: 'hidden' }, sessionPresentation: configuredWorkspaceSession },
      params: {}
    }
  });
  await tick();
}

function sidebar(): HTMLElement | null {
  return document.querySelector('aside[aria-label="Administration sidebar"]');
}

const destinations = [
  ['/admin/connectors', 'Connectors', true],
  ['/admin/openapi-connectors', 'Connectors', true],
  ['/admin/downstream-mcp-connectors', 'Connectors', true],
  ['/admin/portable-connectors', 'Connectors', true],
  ['/admin/connectors/example/configuration', 'Connectors', false],
  ['/admin/access/permissions/filesystem', 'Access', true],
  ['/admin/skill-sources', 'Skill Sources', true],
  ['/admin/insights/logs', 'Insights', true],
  ['/admin/agent-diagnostics', 'Agent diagnostics', true],
  ['/admin/system-settings', 'System settings', true],
  ['/admin/%73ystem-settings', 'System settings', true]
] as const;

test('section changes keep the same sidebar and account controls while updating the active destination and width', async (): Promise<void> => {
  await mountLayout();
  const originalSidebar = sidebar();
  const account = originalSidebar?.querySelector('button[aria-haspopup="menu"]');
  expect(originalSidebar).not.toBeNull();
  expect(account).not.toBeNull();

  for (const [pathname, label, wide] of destinations) {
    route.url.pathname = pathname;
    await tick();
    expect(sidebar()).toBe(originalSidebar);
    expect(sidebar()?.querySelector('button[aria-haspopup="menu"]')).toBe(account);
    expect([...document.querySelectorAll('nav[aria-label="Administration navigation"] a[aria-current="page"]')].map((link) => link.textContent?.trim())).toEqual([label]);
    expect(document.querySelector('.content-width')?.classList.contains('wide')).toBe(wide);
  }
});

test('preserves scroll within a feature but resets it when a different feature opens', async (): Promise<void> => {
  route.url.pathname = '/admin/access';
  await mountLayout();
  const heading = document.querySelector('h1');
  const content = heading?.closest<HTMLElement>('section[aria-busy]');
  expect(content).toBeTruthy();
  if (!content) return;

  content.scrollTop = 100;
  route.url.pathname = '/admin/access/permissions/filesystem';
  await tick();
  expect(content.scrollTop).toBe(100);

  route.url.pathname = '/admin/insights/logs';
  await tick();
  expect(content.scrollTop).toBe(0);

  content.scrollTop = 100;
  route.url.pathname = '/admin/agent-diagnostics';
  await tick();
  expect(content.scrollTop).toBe(100);
});

test('blocks content during cross-scope loads but not same-scope or shallow navigation', async (): Promise<void> => {
  route.url.pathname = '/admin/access';
  const history = new WorkspaceNavigationHistory(route.url, true);
  await mountLayout(history);
  const content = document.querySelector<HTMLElement>('section[aria-busy]');
  expect(content).not.toBeNull();

  pending.url.pathname = '/admin/access/permissions/connectors';
  await tick();
  expect(content?.getAttribute('aria-busy')).toBe('false');
  expect(content?.querySelector('[inert]')).toBeNull();

  pending.url.pathname = '/admin/connectors';
  await tick();
  expect(content?.getAttribute('aria-busy')).toBe('true');
  expect(content?.querySelector('[inert]')).not.toBeNull();

  history.noteShallowNavigation(pending.complete);
  await tick();
  expect(content?.getAttribute('aria-busy')).toBe('false');
  expect(content?.querySelector('[inert]')).toBeNull();
});

test('committed pathname changes close the account menu without replacing its trigger', async (): Promise<void> => {
  await mountLayout();
  const account = sidebar()?.querySelector<HTMLButtonElement>('button[aria-haspopup="menu"]');
  expect(account).toBeTruthy();
  account?.click();
  await tick();
  expect(account?.getAttribute('aria-expanded')).toBe('true');

  route.url.pathname = '/admin/access';
  await tick();
  expect(sidebar()?.querySelector('button[aria-haspopup="menu"]')).toBe(account);
  expect(account?.getAttribute('aria-expanded')).toBe('false');
});
