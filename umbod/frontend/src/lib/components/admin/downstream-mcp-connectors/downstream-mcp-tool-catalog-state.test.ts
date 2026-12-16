import type { DownstreamMcpTool } from '#lib/admin/downstream-mcp-connectors.js';
import { describe, expect, test } from 'vitest';
import { DownstreamMcpToolCatalogState } from './downstream-mcp-tool-catalog-state.svelte';

function createTool(index: number, overrides: Partial<DownstreamMcpTool> = {}): DownstreamMcpTool {
  return { name: `tool-${index}`, title: `Tool ${index}`, description: `Description ${index}`, input_schema: {}, output_schema: null, activation_status: 'disabled', ...overrides };
}
function createTools(count: number): DownstreamMcpTool[] { return Array.from({ length: count }, (_, index) => createTool(index + 1)); }

describe('DownstreamMcpToolCatalogState', () => {
  test.each([
    ['name', { name: 'InvoiceLookup' }, 'InvoiceLookup'],
    ['title', { title: 'Invoice lookup' }, 'tool-1'],
    ['description', { description: 'Looks up invoices' }, 'tool-1']
  ])('searches case-insensitively across %s', (_, overrides, expectedName) => {
    const state = new DownstreamMcpToolCatalogState([createTool(1, overrides), createTool(2)]);
    state.listing.setSearch('INVOICE');
    expect(state.listing.filteredTools.map((tool) => tool.name)).toEqual([expectedName]);
  });

  test('filters activation status and reports total and filtered counts', () => {
    const state = new DownstreamMcpToolCatalogState([createTool(1, { activation_status: 'enabled' }), createTool(2)]);
    state.listing.setStatusFilter('enabled');
    expect(state.listing.totalCount).toBe(2);
    expect(state.listing.filteredCount).toBe(1);
    expect(state.listing.filteredTools[0]?.name).toBe('tool-1');
  });

  test('paginates at each supported size and resets after filter changes', () => {
    const state = new DownstreamMcpToolCatalogState(createTools(125));
    state.listing.nextPage();
    expect(state.listing.page).toBe(2);
    state.listing.setSearch('tool');
    expect(state.listing.page).toBe(1);
    state.listing.nextPage();
    state.listing.setStatusFilter('disabled');
    expect(state.listing.page).toBe(1);
    state.listing.nextPage();
    state.listing.setPageSize('50');
    expect(state.listing.page).toBe(1);
    expect(state.listing.paginatedTools).toHaveLength(50);
    state.listing.setPageSize('100');
    expect(state.listing.paginatedTools).toHaveLength(100);
  });

  test.each([
    ['enabled', 'disabled'],
    ['disabled', 'enabled']
  ] as const)('updates a tool to %s immutably while preserving view state', (activationStatus, initialStatus) => {
    const originalTools = [createTool(1, { activation_status: initialStatus }), createTool(2)];
    const state = new DownstreamMcpToolCatalogState(originalTools);
    state.listing.setSearch('tool');
    state.listing.setStatusFilter('all');
    state.listing.setPageSize('50');

    state.setToolActivation('tool-1', activationStatus);

    expect(state.tools).not.toBe(originalTools);
    expect(state.tools[0]).not.toBe(originalTools[0]);
    expect(state.tools[0]?.activation_status).toBe(activationStatus);
    expect(state.tools[1]).toBe(originalTools[1]);
    expect(state.listing.search).toBe('tool');
    expect(state.listing.statusFilter).toBe('all');
    expect(state.listing.pageSize).toBe(50);
    expect(state.listing.page).toBe(1);
  });

  test('retains a dirty draft after failure and promotes it only after success', () => {
    const state = new DownstreamMcpToolCatalogState([createTool(1)]);
    state.setToolActivation('tool-1', 'enabled');
    expect(state.dirty).toBe(true);
    expect(JSON.parse(state.activationRequestJson())).toEqual([{ operationName: 'tool-1', activationStatus: 'enabled' }]);
    state.beginSave();
    state.setToolActivation('tool-1', 'disabled');
    expect(state.tools[0]?.activation_status).toBe('enabled');
    state.finishSave();
    expect(state.dirty).toBe(true);
    state.beginSave();
    state.finishSave({ 'tool-1': 'enabled' });
    expect(state.dirty).toBe(false);
  });

  test('reconciles partial policy success and authoritative activation failure state', () => {
    const state = new DownstreamMcpToolCatalogState([createTool(1)], [{ tool_id: 'tool-1', mode: 'direct', revision: 1 }]);
    state.invocationPolicies.setMode('tool-1', 'ask');
    state.setToolActivation('tool-1', 'enabled');

    state.invocationPolicies.rebase([{ tool_id: 'tool-1', mode: 'ask', revision: 2 }]);
    state.reconcileAuthoritativeActivations({ 'tool-1': 'disabled' });

    expect(state.invocationPolicies.changes).toEqual([]);
    expect(state.changedTools).toEqual([{ operationName: 'tool-1', activationStatus: 'enabled' }]);
  });

  test('provides safe empty and no-match states', () => {
    const empty = new DownstreamMcpToolCatalogState([]);
    expect(empty.listing.totalCount).toBe(0);
    expect(empty.listing.filteredCount).toBe(0);
    expect(empty.listing.pageCount).toBe(1);
    expect(empty.listing.paginatedTools).toEqual([]);
    const noMatch = new DownstreamMcpToolCatalogState(createTools(2));
    noMatch.listing.setSearch('absent');
    expect(noMatch.listing.totalCount).toBe(2);
    expect(noMatch.listing.filteredCount).toBe(0);
    expect(noMatch.listing.pageCount).toBe(1);
    expect(noMatch.listing.canGoNext).toBe(false);
  });
});
