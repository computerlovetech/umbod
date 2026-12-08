import { render } from 'svelte/server';
import { Window } from 'happy-dom';
import { createRawSnippet } from 'svelte';
import { afterEach, describe, expect, test, vi } from 'vitest';
import WorkspaceShell from './WorkspaceShell.svelte';
import { WorkspaceShellState, type WorkspaceNavigationContext } from './workspace-shell-state.svelte';

const navigating = vi.hoisted(() => ({
  to: null as { url: URL } | null,
  from: null as { url: URL } | null
}));
const paths = vi.hoisted(() => ({ base: '' }));
vi.mock('$app/state', () => ({ navigating }));
vi.mock('$app/paths', () => ({ resolve: (pathname: string): string => `${paths.base}/${pathname.replace(/^\//, '')}` }));
afterEach((): void => { navigating.to = null; navigating.from = null; paths.base = ''; });

const navigationItems = [
  { id: 'dashboard', label: 'Dashboard', href: '/dashboard' },
  { id: 'tools', label: 'Tools', href: '/connectors' }
] as const;

describe('workspace shell public interface', () => {
  test('renders only supplied navigation with neutral account fallback and wide content', () => {
    const logout = vi.fn<() => Promise<void>>().mockResolvedValue();
    const { body } = render(WorkspaceShell, { props: {
      workspaceLabel: 'Workspace', homeHref: '/dashboard', navigationItems,
      activeItem: 'dashboard', accountFallback: 'Signed in', contentWidth: 'wide',
      children: createRawSnippet(() => ({ render: (): string => '<p>Catalogue</p>' })),
      logout: { logout }
    } });
    expect(body).toContain('Workspace sidebar');
    expect(body).toContain('Workspace navigation');
    expect(body).toContain('href="/dashboard"');
    expect(body).toContain('aria-current="page"');
    expect(body).toContain('Signed in');
    expect(body).toContain('content-width wide');
    expect(body).toContain('Catalogue');
    expect(body).not.toContain('/admin');
    expect(body).not.toContain('Administration');
    expect(logout).not.toHaveBeenCalled();
  });

  test('a deployed base prefixes links once without changing pending navigation matching', (): void => {
    paths.base = '/embedded';
    navigating.from = { url: new URL('https://umbod.test/embedded/dashboard') };
    navigating.to = { url: new URL('https://umbod.test/embedded/connectors') };
    const { body } = render(WorkspaceShell, { props: {
      workspaceLabel: 'Workspace', homeHref: '/dashboard', navigationItems,
      activeItem: 'dashboard',
      backLink: { label: 'Back to workspace', href: '/embedded/files?node=a%2Fb%3Fc#selected' },
      children: createRawSnippet(() => ({ render: (): string => '<p>Catalogue</p>' }))
    } });
    const document = new Window().document;
    document.body.innerHTML = body;
    expect(document.querySelector('.brand')?.getAttribute('href')).toBe('/embedded/dashboard');
    expect(document.querySelector('nav a[aria-current="page"]')?.getAttribute('href')).toBe('/embedded/connectors');
    expect(document.querySelector('.workspace-back')?.getAttribute('href')).toBe('/embedded/files?node=a%2Fb%3Fc#selected');
  });

  test('an inert design preview account label offers no live account controls', (): void => {
    const { body } = render(WorkspaceShell, { props: {
      workspaceLabel: 'Workspace', homeHref: '/dashboard', navigationItems,
      activeItem: 'dashboard', accountFallback: 'Design preview',
      children: createRawSnippet(() => ({ render: (): string => '<p>Catalogue</p>' }))
    } });
    expect(body).toContain('Design preview');
    expect(body).not.toContain('aria-haspopup="menu"');
    expect(body).not.toContain('Log out');
  });

  test.each([false, true])('explicit content loading marks the whole main view busy: %s', (contentLoading): void => {
    const { body } = render(WorkspaceShell, { props: {
      workspaceLabel: 'Workspace', homeHref: '/dashboard', navigationItems,
      activeItem: 'dashboard', contentLoading,
      children: createRawSnippet(() => ({ render: (): string => '<p>Catalogue</p>' }))
    } });
    expect(body).toContain(`aria-busy="${contentLoading}"`);
    expect(body.includes('content-loading active')).toBe(contentLoading);
    expect(body.includes(' inert')).toBe(contentLoading);
    expect(body).toContain('Workspace sidebar');
  });

  test('pending navigation follows supplied links without marking unrelated or same-page navigation busy', () => {
    let context: WorkspaceNavigationContext = {
      activeItem: 'dashboard', navigationItems, destinationPath: null, originPath: '/dashboard'
    };
    const state = new WorkspaceShellState(() => context);
    expect(state.displayedActiveItem).toBe('dashboard');
    context = { ...context, destinationPath: '/connectors' };
    expect(state.pendingNavigationItem?.id).toBe('tools');
    expect(state.displayedActiveItem).toBe('tools');
    context = { ...context, destinationPath: '/unrelated' };
    expect(state.pendingNavigationItem).toBeUndefined();
    context = { ...context, destinationPath: '/dashboard' };
    expect(state.pendingNavigationItem).toBeUndefined();
    context = { ...context, destinationPath: '/connectors', originPath: '/connectors' };
    expect(state.pendingNavigationItem).toBeUndefined();
  });

  test.each([
    ['/admin/access/permissions/connectors', '/admin/access/permissions/filesystem', true],
    ['/admin/access/permissions/filesystem', '/admin/access/permissions/connectors', true],
    ['/admin/access/permissions/connectors', '/admin/access/permissions/connectors', false]
  ] as const)('permission navigation from %s to %s marks the content busy: %s', (origin, destination, busy): void => {
    navigating.from = { url: new URL(origin, 'https://umbod.test') };
    navigating.to = { url: new URL(destination, 'https://umbod.test') };
    const { body } = render(WorkspaceShell, { props: {
      workspaceLabel: 'Workspace', homeHref: '/dashboard',
      navigationItems: [{ id: 'access', label: 'Access', href: '/admin/access' }],
      activeItem: 'access',
      children: createRawSnippet(() => ({ render: (): string => '<p>Permissions</p>' }))
    } });
    expect(body).toContain(`aria-busy="${busy}"`);
    expect(body.includes('content-loading active')).toBe(busy);
    expect(body.includes(' inert')).toBe(busy);
    const document = new Window().document;
    document.body.innerHTML = body;
    expect(document.querySelector('nav a[aria-current="page"]')?.textContent.trim()).toBe('Access');
  });

  test.each([
    ['/admin/access/permissions/connectors', '/admin/access/permissions/filesystem', false],
    ['/admin/access/permissions/filesystem', '/admin/access/permissions/connectors', false],
    ['/admin/access', '/admin/access/namespaces', false],
    ['/admin/access/namespaces', '/admin/access/agent-tokens', false],
    ['/admin/access/permissions/connectors', '/admin/connectors', true],
    ['/admin/connectors', '/admin/access/permissions/filesystem', true],
    ['/admin/access-other', '/admin/access/permissions/filesystem', true]
  ] as const)('scoped navigation from %s to %s marks shell pending: %s', (originPath, destinationPath, pending): void => {
    const state = new WorkspaceShellState(() => ({
      activeItem: 'access', navigationItems, originPath, destinationPath,
      navigationScope: '/admin/access'
    }));
    expect(state.navigationPending).toBe(pending);
  });

  test('explicit logout blocks duplicate submissions', async () => {
    const state = new WorkspaceShellState(() => ({
      activeItem: 'dashboard', navigationItems, destinationPath: null, originPath: null
    }));
    const logout = vi.fn<() => Promise<void>>().mockResolvedValue();
    expect(state.loggingOut).toBe(false);
    await Promise.all([state.logout({ logout }), state.logout({ logout })]);
    expect(state.loggingOut).toBe(true);
    expect(logout).toHaveBeenCalledOnce();
  });
});
