import { readFileSync } from 'node:fs';
import { describe, expect, test } from 'vitest';

const connectorPage = readFileSync('src/routes/admin/(connector-workspace)/connectors/+page.svelte', 'utf8');
const downstreamMcpPage = readFileSync('src/lib/components/admin/downstream-mcp-connectors/DownstreamMcpPageContent.svelte', 'utf8');
const downstreamMcpRoute = readFileSync('src/routes/admin/(connector-workspace)/downstream-mcp-connectors/+page.svelte', 'utf8');
const connectorList = readFileSync('src/lib/components/admin/connectors/ConnectorList.svelte', 'utf8');
const downstreamMcpWorkspace = readFileSync('src/lib/components/admin/downstream-mcp-connectors/DownstreamMcpWorkspace.svelte', 'utf8');
const nativeState = readFileSync('src/lib/components/admin/connectors/connector-list-state.svelte.ts', 'utf8');
const downstreamState = readFileSync('src/lib/components/admin/downstream-mcp-connectors/downstream-mcp-workspace-state.svelte.ts', 'utf8');
const selectionController = readFileSync('src/lib/components/admin/shared/selection-detail-controller.svelte.ts', 'utf8');
const gettingStarted = readFileSync('src/lib/components/getting-started/GettingStarted.svelte', 'utf8');
const sidebarList = readFileSync('src/lib/components/domains/connectors/ConnectorSidebarList.svelte', 'utf8');
const workspaceFrame = readFileSync('src/lib/components/admin/connectors/ConnectorWorkspaceFrame.svelte', 'utf8');
const publicationAction = readFileSync('src/lib/components/admin/connectors/ConnectorPublicationMenuAction.svelte', 'utf8');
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

  test('all connector workspaces use shared selection detail and centralized URL replacement', () => {
    for (const state of [nativeState, downstreamState]) expect(state).toContain('SelectionDetailController');
    expect(selectionController).toContain('MountedDetailProxy');
    for (const component of connectorLists) {
      expect(component).not.toContain("searchParams.set('connector'");
      expect(component).not.toContain('function selectConnector');
    }
    expect(connectorList).toContain('BrowserSelectionUrlAdapter');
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

  test('native catalog uses shared publication submission behavior', () => {
    expect(connectorList).toContain('import ConnectorPublicationMenuAction');
    expect(connectorList).toContain('<ConnectorPublicationMenuAction');
    expect(connectorList).not.toContain('<form method="POST" action={connector.canPublish');

    expect(publicationAction).toContain('method="POST"');
    expect(publicationAction).toContain('<input type="hidden" name="connectorId"');
    expect(publicationAction).toContain('use:browserSubmit');
    expect(publicationAction).toContain('pendingState.start');
    expect(publicationAction).toContain('pendingState.stop');
    expect(publicationAction).toContain('loadingLabel={`${actionLabel}ing...`}');
    expect(publicationAction).toContain('onrequest(event, connectorName, actionLabel)');
  });

  test('native catalog uses shared detail summary presentation', () => {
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
