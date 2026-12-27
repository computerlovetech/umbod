import { render } from 'svelte/server';
import { Window } from 'happy-dom';
import { afterEach, describe, expect, test, vi } from 'vitest';
import ErrorPage from './+error.svelte';
import { resolveWorkspaceSession } from '#lib/workspace/session-presentation.js';
import { workspaceSessionKey } from '#lib/workspace/workspace-session-context.js';
import { logoutNavigation } from '#lib/admin/infrastructure/logout.js';
import { revisionDependencies, revisionPair, submittedConnector } from '#lib/admin/sdk-connectors/fixtures.test-support.js';
import { navigateToSignIn } from '#lib/admin/infrastructure/transport.js';

const state = vi.hoisted(() => ({ page: { status: 401, error: { message: 'private diagnostics and token' } } }));
vi.mock('$app/state', () => state);

afterEach((): void => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('root error page', () => {
  test.each([401, 403, 404, 500])('renders safe status %s without automatic navigation', (status) => {
    state.page.status = status;
    const assign = vi.fn();
    vi.stubGlobal('window', { location: { assign } });
    const logout = vi.spyOn(logoutNavigation, 'logout').mockResolvedValue();
    const { body } = render(ErrorPage);
    expect(body).toContain(status === 401 || status === 403 ? 'Access denied' : 'Page unavailable');
    expect(body).not.toContain(state.page.error.message);
    const document = new Window().document;
    document.body.innerHTML = body;
    const actions = [...document.querySelectorAll('button')].map((button) => button.textContent);
    expect(actions.includes('Sign in again')).toBe(status === 401);
    if (status === 401) expect(body).toContain('Your sign-in was not accepted by the API.');
    if (status === 403) expect(body).toContain('You do not have permission');
    if (status >= 404) expect(body).toContain('This page could not be loaded.');
    expect(actions.includes('Log out')).toBe(status === 401 || status === 403);
    expect(logout).not.toHaveBeenCalled();
    expect(assign).not.toHaveBeenCalled();
  });

  test.each([401, 403])('Local mode shows denial without account actions for %s', (status): void => {
    state.page.status = status;
    const session = { presentation: () => resolveWorkspaceSession('local'), accountContent: () => undefined };
    const { body } = render(ErrorPage, { context: new Map([[workspaceSessionKey, session]]) });
    expect(body).toContain('Access denied');
    expect(body).toContain('unavailable in your local workspace');
    expect(body).not.toMatch(/Sign in|Log out/);
  });

  test('returns to the exact SDK revision review after sign-in', (): void => {
    const pathname = '/admin/sdk-connectors';
    const search = '?' + new URLSearchParams({
      connector: submittedConnector.connector_id, ...revisionPair, review_id: revisionDependencies.review_id
    }).toString();
    const assign = vi.fn();
    vi.stubGlobal('window', { location: { pathname, search, hash: '', assign } });
    navigateToSignIn();
    expect(assign).toHaveBeenCalledExactlyOnceWith('/oauth2/sign_in?rd=' + encodeURIComponent(pathname + search));
  });

  test('navigates only when the explicit sign-in action is invoked', () => {
    const assign = vi.fn();
    vi.stubGlobal('window', { location: { pathname: '/admin/downstream-mcp-connectors', search: '?connector=billing', hash: '#tools', assign } });
    expect(assign).not.toHaveBeenCalled();
    navigateToSignIn();
    expect(assign).toHaveBeenCalledExactlyOnceWith('/oauth2/sign_in?rd=%2Fadmin%2Fdownstream-mcp-connectors%3Fconnector%3Dbilling%23tools');
  });
});
