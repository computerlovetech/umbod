import { readFileSync } from 'node:fs';
import { describe, expect, test } from 'vitest';

const connectorPage = readFileSync('src/routes/admin/(connector-workspace)/sdk-connectors/+page.svelte', 'utf8');
const downstreamMcpPage = readFileSync('src/lib/components/admin/downstream-mcp-connectors/DownstreamMcpPageContent.svelte', 'utf8');
const downstreamMcpRoute = readFileSync('src/routes/admin/(connector-workspace)/downstream-mcp-connectors/+page.svelte', 'utf8');
const connectorList = readFileSync('src/lib/components/admin/sdk-connectors/SdkConnectorWorkspace.svelte', 'utf8');
const downstreamMcpWorkspace = readFileSync('src/lib/components/admin/downstream-mcp-connectors/DownstreamMcpWorkspace.svelte', 'utf8');
const downstreamState = readFileSync('src/lib/components/admin/downstream-mcp-connectors/downstream-mcp-workspace-state.svelte.ts', 'utf8');
const selectionController = readFileSync('src/lib/components/admin/shared/selection-detail-controller.svelte.ts', 'utf8');
const gettingStarted = readFileSync('src/lib/components/getting-started/GettingStarted.svelte', 'utf8');
const sidebarList = readFileSync('src/lib/components/domains/connectors/ConnectorSidebarList.svelte', 'utf8');
const workspaceFrame = readFileSync('src/lib/components/admin/connectors/ConnectorWorkspaceFrame.svelte', 'utf8');
const detailSummary = readFileSync('src/lib/components/domains/connectors/ConnectorDetailSummary.svelte', 'utf8');

const connectorLayout = readFileSync('src/routes/admin/(connector-workspace)/+layout.svelte', 'utf8');
const connectorLists = [connectorList, downstreamMcpWorkspace];

describe('admin connector shared presentation', () => {
  test('connector and getting started pages compose the same neutral subpage container', (): void => {
    for (const page of [connectorLayout, gettingStarted]) {
      expect(page).toContain('import SubpageContainer');
      expect(page).toContain('<SubpageContainer');
      expect(page).not.toContain('ConnectorTabs');
      expect(page).not.toContain('<div class="connector-page-header"');
    }
  });

  test('the shared connector layout owns the sole Add connector trigger', () => {
    expect(connectorLayout).toContain('<AddConnector state={addConnector}');
    for (const page of [connectorPage, downstreamMcpPage]) expect(page).not.toContain('<AddConnector');
  });

  test('mixed workspace owns inventory empty and failure presentation', () => {
    expect(workspaceFrame).toContain('<ConnectorListEmptyState');
    expect(workspaceFrame).toContain('Could not load connectors: {unavailableLabels}');
    for (const component of connectorLists) {
      expect(component).not.toContain('<ConnectorListEmptyState');
    }
  });

  test('keeps connector workspaces keyed without effect synchronization', () => {
    expect(connectorPage).toContain('{#key data}');
    expect(downstreamMcpRoute).toContain('{#key data}');
    for (const list of connectorLists) expect(list).not.toContain('$effect');
  });

  test('connector workspaces centralize selection URLs and MCP uses shared detail loading', () => {
    expect(downstreamState).toContain('SelectionDetailController');
    expect(selectionController).toContain('MountedDetailProxy');
    for (const component of connectorLists) {
      expect(component).not.toContain("searchParams.set('connector'");
      expect(component).not.toContain('function selectConnector');
    }
    expect(connectorList).toContain('navigate(connectorWorkspaceHref(row, state.requestedCapability))');
    expect(downstreamMcpPage).toContain('BrowserSelectionUrlAdapter');
  });

  test('connector lists share sidebar presentation while retaining parent actions', () => {
    for (const list of connectorLists) {
      expect(list).toContain('import UnifiedConnectorWorkspace');
      expect(list).toContain('<UnifiedConnectorWorkspace');
      expect(list).toContain('rowForItem=');
      expect(list).toContain('{#snippet actions(');
      expect(list).toContain('<AdminSidebarActionMenu');
      expect(list).not.toContain('<ul class="connector-list"');
    }

    expect(connectorLayout).toContain('<ConnectorWorkspaceFrame');
    expect(workspaceFrame).toContain('<ConnectorSidebarList');
    expect(workspaceFrame).toContain('<SplitWorkspace');
    expect(sidebarList).toContain('{#each rows as row (row.key)}');
    expect(sidebarList).toContain('aria-pressed={selectedId === item.id}');
    expect(sidebarList).toContain('{@render metadata(item)}');
    expect(sidebarList).toContain('{@render actions(item)}');
  });

  test('connector workspaces share publication confirmation and own their mutations', (): void => {
    for (const workspace of connectorLists) {
      expect(workspace).toContain('<PublicationConfirmationModal');
      expect(workspace).toContain('state.requestPublication(');
      expect(workspace).toContain('state.confirmPublication');
      expect(workspace).toContain('state.cancelPublication');
    }
    expect(connectorList).toContain('loading={runtime.isSavingPublication()}');
    expect(connectorList).toContain('disabled={runtime.controlsDisabled}');
  });

  test('SDK workspace uses shared detail summary presentation', (): void => {
    expect(connectorList).toContain('import ConnectorDetailSummary');
    expect(connectorList).toContain('<ConnectorDetailSummary');
    expect(connectorList).toContain('{#snippet statusOverview()}');
    expect(connectorList).toContain('<ConnectorStatusOverview');
    expect(connectorList).toContain('{#snippet technicalDetails()}');
    expect(connectorList).not.toContain('<article class="connector-detail"');

    expect(detailSummary).toContain('<article class="connector-detail"');
    expect(detailSummary).toContain('<PublicationStatus');
    expect(detailSummary).toContain('{@render summary()}');
    expect(detailSummary).toContain("import Disclosure from '#lib/components/primitives/disclosure/Disclosure.svelte'");
    expect(detailSummary).toMatch(/\{#if technicalDetails\}[\s\S]*?<Disclosure\b[^>]*>[\s\S]*?\{@render technicalDetails\(\)\}[\s\S]*?<\/Disclosure>/);
    expect(detailSummary).toContain('.summary-row');
  });
});
