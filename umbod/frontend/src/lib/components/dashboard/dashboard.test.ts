import { render } from 'svelte/server';
import { renderWorkspace } from '#lib/components/workspace/render-workspace.test-support.js';
import { InMemoryAttemptScheduler } from '#lib/personal-connections/infrastructure/in-memory-attempt-scheduler.js';
import { describe, expect, test, vi } from 'vitest';
import type { ToastApi } from '#lib/components/feedback/toast-state.svelte.js';
import type { DashboardApi } from '#lib/dashboard/api.js';
import { InMemoryDashboardApi } from '#lib/dashboard/infrastructure/in-memory-api.js';
import { catalogue, personalConnector, sharedConnector } from '#lib/dashboard/test-fixtures.js';
import type { CatalogueCapability } from '#lib/dashboard/domain/schemas.js';
import type { DashboardController } from '#lib/dashboard/state/port.js';
import { DashboardState } from '#lib/dashboard/state/dashboard-state.svelte.js';
import { authorizationHealth, selection } from '#lib/personal-connections/test-fixtures.js';
import type { PersonalConnectionsApi } from '#lib/personal-connections/api.js';
import { InMemoryPersonalConnectionsApi } from '#lib/personal-connections/infrastructure/in-memory-api.js';
import CatalogueCapabilities from './CatalogueCapabilities.svelte';
import ConnectorWorkspace from './ConnectorWorkspace.svelte';
import ConnectorsPage from './ConnectorsPage.svelte';

vi.mock('#lib/components/feedback/index.js', () => ({
  useToast: (): ToastApi => ({
    success: (): number => 1, warning: (): number => 1, error: (): number => 1, dismiss: (): void => {}
  })
}));

async function loadedController(): Promise<DashboardController> {
  const state: DashboardController = new DashboardState(
    new InMemoryDashboardApi(catalogue),
    new InMemoryPersonalConnectionsApi([selection], { calendar: authorizationHealth }),
    undefined,
    new InMemoryAttemptScheduler()
  );
  await state.loadCatalogue();
  return state;
}

describe('connector catalogue presentation', () => {
  test('hides privileged navigation until the independent current-user read completes', (): void => {
    const currentUser = vi.fn();
    const body = renderWorkspace(ConnectorsPage, { props: {
      createWorkspaceApi: () => ({ profile: { get: currentUser } }),
      createApi: (): DashboardApi => new InMemoryDashboardApi(catalogue),
      createPersonalApi: (): PersonalConnectionsApi => new InMemoryPersonalConnectionsApi([])
    } }, '/connectors').body;
    expect(body).toContain('aria-label="Workspace sidebar"');
    expect(body).toContain('aria-label="Workspace navigation"');
    expect(body).toContain('Your account');
    expect(currentUser).not.toHaveBeenCalled();
    expect(body).toContain('href="/dashboard"');
    expect(body).toContain('aria-busy="true"');
    for (const path of ['/admin', '/admin/connectors', '/admin/access', '/admin/access/permissions/connectors', '/admin/access/permissions/filesystem', '/admin/mcp-setup', '/admin/instance-configuration']) {
      expect(body.includes(`href="${path}"`)).toBe(false);
    }
  });

  test('initial render scopes loading to connectors without usage controls', (): void => {
    const api: DashboardApi = new InMemoryDashboardApi(catalogue);
    const personal: PersonalConnectionsApi = new InMemoryPersonalConnectionsApi([]);
    const list = vi.spyOn(api.catalogue, 'list');
    const personalList = vi.spyOn(personal.connections, 'list');
    const body = renderWorkspace(ConnectorsPage, { props: {
      createApi: (): DashboardApi => api,
      createPersonalApi: (): PersonalConnectionsApi => personal
    } }, '/connectors').body;
    expect(body).toContain('Connectors</h1>');
    expect(body).not.toContain('Your usage');
    expect(body).not.toContain('Refresh usage');
    expect(body).toContain('Connectors');
    expect(body).not.toContain('content-loading active');
    expect(body).not.toContain('inert');
    expect(body).toContain('aria-busy="true"');
    expect(body).not.toContain('Loading connectors');
    expect(body).not.toContain('MCP setup');
    expect(body).not.toContain('https://umbod.test/mcp');
    expect(body).not.toContain('/admin');
    expect(body).not.toContain('Connections');
    expect(body).not.toContain('Manage group permissions');
    expect((body.match(/<h1/g) ?? []).length).toBe(1);
    expect(list).not.toHaveBeenCalled();
    expect(personalList).not.toHaveBeenCalled();
  });

  test('lists all apps and opens details only in the selected app overview', async (): Promise<void> => {
    const state = await loadedController();
    const body = render(ConnectorWorkspace, { props: { state } }).body;
    for (const connector of catalogue.connectors) {
      expect(body).toContain(connector.display_name);
      expect(body).not.toContain(connector.capability_description);
    }
    expect(body).not.toMatch(/MCP server|Organisation-managed|Shared authorization|Personal authorization|Read calendar events/);
    state.selectConnector('downstream_mcp:shared');
    const expanded = render(ConnectorWorkspace, { props: { state } }).body;
    expect(expanded).toContain('Overview');
    expect(expanded).toContain('Permissions');
    expect(expanded).toContain('Read calendar events');
    expect(expanded).not.toContain('aria-label="Personal access"');
  });

  test('disambiguates identical connector names in the list and detail', async (): Promise<void> => {
    const state = new DashboardState(new InMemoryDashboardApi({
      ...catalogue, connectors: [sharedConnector, { ...sharedConnector, kind: 'sdk' }]
    }), new InMemoryPersonalConnectionsApi([]));
    await state.loadCatalogue();
    const list = render(ConnectorWorkspace, { props: { state } }).body;
    expect(list).toContain('Shared calendar · MCP');
    expect(list).toContain('Shared calendar · SDK');
    state.selectConnector('sdk:shared');
    expect(render(ConnectorWorkspace, { props: { state } }).body).toContain('Shared calendar · SDK');
  });

  test('selected personal connector embeds its existing personal access controls', async (): Promise<void> => {
    const state = await loadedController();
    state.selectConnector('downstream_mcp:calendar');
    await state.personalCard('calendar')!.start();
    const body = render(ConnectorWorkspace, { props: { state } }).body;
    expect(body).toContain(personalConnector.capability_description);
    expect(body).not.toContain('Read calendar events');
    expect(body).toContain('aria-label="Personal access"');
    expect(body).toContain('Continue sign-in');
    expect(body).toContain('Personal access actions for Calendar');
    expect(body).not.toContain('Cancel sign-in');
    expect(body).not.toContain('href="/admin');
  });

  test('workspace does not expose management navigation or editing controls', async (): Promise<void> => {
    const state = await loadedController();
    const body = render(ConnectorWorkspace, { props: { state } }).body;
    expect(body).not.toContain('Manage in Connectors');
    expect(body).not.toContain('href="/admin');
    expect(body).not.toMatch(/Publish|Unpublish|Published|Unpublished/);
    expect(body).not.toContain('Edit connector');
    expect(body).not.toContain('Delete connector');
  });

  test('shows descriptions for all capability kinds without tabs', (): void => {
    const capabilities: CatalogueCapability[] = [
      { kind: 'tool', key: 'events', name: 'Events', description: 'Read calendar events', input_schema: {}, output_schema: { status: 'absent' } },
      { kind: 'prompt', key: 'agenda', name: 'Agenda', description: 'Prepare an agenda' },
      { kind: 'resource', key: 'calendar', name: 'Calendar', description: 'Calendar resource description' },
      { kind: 'resource_template', key: 'event', name: 'Event', description: 'Event template description' }
    ];
    const body = render(CatalogueCapabilities, { props: { capabilities } }).body;
    for (const capability of capabilities) expect(body).toContain(capability.description);
    expect(body).not.toContain('role="tab"');
  });
});
