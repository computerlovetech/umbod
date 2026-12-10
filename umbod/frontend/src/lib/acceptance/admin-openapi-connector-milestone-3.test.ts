import { render } from 'svelte/server';
import { describe, expect, test } from 'vitest';
import ImportCatalogPanel from '#lib/components/admin/openapi-connectors/ImportCatalogPanel.svelte';
import { ImportCatalogState } from '#lib/components/admin/openapi-connectors/import-catalog-state.svelte.js';

describe('OpenAPI connector administration milestone 3', () => {
  test('file import accepts a valid hostname entered without adding a hostname chip', () => {
    const state = new ImportCatalogState();
    state.selectFiles([new File(['{}'], 'api.json', { type: 'application/json' })]);
    state.setHostInput('api.example.com');

    expect(state.beginFileSubmit()).toBe(true);
    expect(state.hostError).toBe('');
  });

  test('URL import accepts a valid hostname entered without adding a hostname chip', () => {
    const state = new ImportCatalogState();
    state.setMode('url');
    state.setUrl('https://api.example.com/openapi.json');
    state.setHostInput('api.example.com');

    expect(state.beginUrlSubmit()).toBe(true);
    expect(state.hostError).toBe('');
  });

  test('file import submits the hostname currently entered in the visible field', () => {
    const { body } = render(ImportCatalogPanel, { props: { connectorId: 'billing' } });

    expect(body).toMatch(/id="approved-host-file"[^>]*name="approved_hosts"/);
  });

  test('URL import submits the hostname currently entered in the visible field', () => {
    const { body } = render(ImportCatalogPanel, {
      props: {
        connectorId: 'billing',
        action: {
          status: 'invalid',
          mode: 'url',
          message: 'Retry the import',
          url: 'https://api.example.com/openapi.json'
        }
      }
    });

    expect(body).toMatch(/id="approved-host-url"[^>]*name="approved_hosts"/);
  });
});
