import { createRawSnippet, mount, tick, unmount } from 'svelte';
import { SvelteMap, SvelteURL } from 'svelte/reactivity';
import { afterEach, expect, test, vi } from 'vitest';
import type { UnifiedConnectorRow } from '#lib/admin/unified-connectors.js';
import ConnectorWorkspaceFrame from './ConnectorWorkspaceFrame.svelte';
import { ConnectorWorkspaceSidebarState } from './connector-workspace-sidebar.svelte.js';

vi.mock('$app/navigation', () => ({ refreshAll: vi.fn() }));
vi.mock('#lib/components/feedback/index.js', () => ({ useToast: vi.fn() }));

let dispose: (() => Promise<void>) | undefined;
afterEach(async (): Promise<void> => {
  await dispose?.();
  dispose = undefined;
});

test('keeps the same icon mounted when a connector becomes a peer or its link changes', async (): Promise<void> => {
  const mcp: UnifiedConnectorRow = { kind: 'mcp', id: 'mcp-id', name: 'Svelte', status: 'Published', iconDataUrl: '/svelte.svg' };
  const portable: UnifiedConnectorRow = { kind: 'portable', id: 'portable-id', name: 'Svelte', description: '', configured: true };
  const unselectedMcp: UnifiedConnectorRow = { ...mcp, id: 'other-mcp-id', name: 'Other MCP' };
  const inventory = [mcp, portable, unselectedMcp];
  const inventoryByPage = new SvelteMap([['current', inventory]]);
  const currentInventory = (): readonly UnifiedConnectorRow[] => inventoryByPage.get('current') ?? inventory;
  const sidebar = new ConnectorWorkspaceSidebarState();
  const url = new SvelteURL('https://umbod.test/admin/downstream-mcp-connectors');
  const onselectMcp = vi.fn<(id: string) => void>();
  const onselectPortable = vi.fn<(id: string) => void>();
  const mcpActions = createRawSnippet<[string]>((id) => ({ render: (): string => `<button>Actions for ${id()}</button>` }));
  const portableActions = createRawSnippet<[string]>(() => ({ render: (): string => '<button>Portable actions</button>' }));
  const unregisterMcp = sidebar.register(inventory, { kind: 'mcp', items: [mcp, unselectedMcp], selectedId: mcp.id, detailLabel: 'MCP detail', onselect: onselectMcp, actions: mcpActions });
  const target = document.createElement('div');
  document.body.append(target);
  const frame = mount(ConnectorWorkspaceFrame, { target, props: {
    get active() { return sidebar.forInventory(currentInventory()); },
    get capability() { return url.searchParams.get('capability'); },
    get unifiedRows() { return currentInventory(); },
    detail: createRawSnippet(() => ({ render: (): string => '<div></div>' }))
  } });
  dispose = async (): Promise<void> => { await unmount(frame); target.remove(); };
  await tick();

  const list = target.querySelector<HTMLUListElement>('ul[aria-label="Connectors"]');
  const iconRow = list?.children[1];
  const image = iconRow?.querySelector('img');
  expect(image).toBeInstanceOf(HTMLImageElement);
  expect(list?.querySelector('button[aria-pressed="true"]')?.textContent).toContain(mcp.name);
  expect(list?.textContent).toContain('Actions for mcp-id');
  expect(list?.textContent).not.toContain('Actions for other-mcp-id');
  expect(list?.textContent).not.toContain('Portable actions');

  const nextInventory = inventory.map((row) => ({ ...row }));
  inventoryByPage.set('current', nextInventory);
  await tick();
  expect(list?.textContent).not.toContain('Actions for mcp-id');
  expect(iconRow?.querySelector('img')).toBe(image);

  sidebar.register(nextInventory, { kind: 'portable', items: [portable], selectedId: portable.id, detailLabel: 'Portable detail', onselect: onselectPortable, actions: portableActions });
  unregisterMcp();
  await tick();

  expect(target.querySelector('ul[aria-label="Connectors"]')).toBe(list);
  expect(list?.children[1]).toBe(iconRow);
  expect(iconRow?.querySelector('img')).toBe(image);
  expect(list?.textContent).not.toContain('Actions for mcp-id');
  expect(list?.textContent).toContain('Portable actions');
  const selected = list?.querySelector<HTMLButtonElement>('button[aria-pressed="true"]');
  expect(selected?.textContent).toContain(portable.name);
  selected?.click();
  expect(onselectPortable).toHaveBeenCalledWith(portable.id);
  expect(onselectMcp).not.toHaveBeenCalled();

  url.searchParams.set('capability', 'prompts');
  await tick();

  expect(iconRow?.querySelector('a')?.getAttribute('href')).toBe('/admin/downstream-mcp-connectors?connector=mcp-id&capability=prompts');
  expect(iconRow?.querySelector('img')).toBe(image);
});
