import { readFileSync } from 'node:fs';
import { describe, expect, test } from 'vitest';

const catalog = readFileSync('src/lib/components/admin/tools/ToolCatalog.svelte', 'utf8');
const connectors = [
  'connectors/ConnectorList',
  'downstream-mcp-connectors/DownstreamMcpToolCatalog',
  'personal-mcp-servers/PersonalToolCatalog',
  'portable-connectors/PortableConnectorTools'
];
const saveBar = readFileSync('src/lib/components/patterns/catalogues/ToolSaveBar.svelte', 'utf8');
const scrollableCatalog = readFileSync('src/lib/components/patterns/catalogues/ScrollableToolCatalog.svelte', 'utf8');

describe('connector tool save visibility acceptance', () => {
  test.each(connectors)('%s uses the shared listing and keeps save actions outside the scrolling region', (path: string): void => {
    const source = readFileSync(`src/lib/components/admin/${path}.svelte`, 'utf8');
    expect(source).toContain('<ToolSaveBar');
    expect(source).toContain('<ToolCatalog ');
    expect(source).not.toContain('<ScrollableToolCatalog');
  });

  test('keeps tool persistence feedback visible across connector types', (): void => {
    expect(saveBar).not.toContain('position: sticky');
    expect(catalog).toContain('<ScrollableToolCatalog');
    expect(scrollableCatalog).toContain('overflow-y: auto');
  });
});
