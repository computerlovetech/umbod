import { createRawSnippet } from 'svelte';
import { render } from 'svelte/server';
import { describe, expect, test, vi } from 'vitest';
import ConnectorWorkspaceFrame from './ConnectorWorkspaceFrame.svelte';

vi.mock('$app/navigation', () => ({ refreshAll: vi.fn() }));
vi.mock('#lib/components/feedback/index.js', () => ({ useToast: vi.fn() }));

describe('ConnectorWorkspaceFrame', () => {
  test('keeps the split workspace with an accessible empty sidebar and blank detail pane', (): void => {
    const detailContent = createRawSnippet(() => ({ render: (): string => '' }));
    const { body } = render(ConnectorWorkspaceFrame, { props: { capability: null, detail: detailContent } });
    const sidebar = body.match(/<aside\b[\s\S]*?<\/aside>/)?.[0];
    const detail = body.match(/<section[^>]*aria-label="Selected connector detail"[^>]*>([\s\S]*?)<\/section>/)?.[1];

    expect(body).toContain('aria-label="Connectors workspace"');
    expect(sidebar).toContain('aria-label="Connectors"');
    expect(sidebar).toMatch(/<strong[^>]*>0<\/strong>/);
    expect(sidebar).toContain('role="img" aria-label="No connectors yet."');
    expect(sidebar).toContain('<svg');
    expect(sidebar).toContain('aria-hidden="true"');
    expect(detail).toBeDefined();
    expect(detail?.replace(/<!--[\s\S]*?-->/g, '').trim()).toBe('');
    expect(body).not.toMatch(/<p\b/);
    expect(body).not.toContain('<button');
    expect(body).not.toContain('<a ');
    expect(body).not.toContain('role="alert"');
  });
});
