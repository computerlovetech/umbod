import { describe, expect, test } from 'vitest';
import { downstreamMcpConfigurationChangesSchema, downstreamMcpConnectorCreateInputSchema, downstreamMcpConnectorSummarySchema, downstreamMcpConnectorConfigurationInputSchema, downstreamMcpConnectorSchema } from './downstream-mcp-connectors';

describe('downstream MCP schemas', () => {
  test('requires a validated capability description in create, update, and response DTOs', () => {
    const metadata = { display_name: 'One', tool_name_prefix: 'One', capability_description: 'Search customer records', public_path: '/mcp/proxies/one' };
    const configuration = { endpoint_url: 'https://one.test/mcp', auth_mode: 'none' as const, bearer_token: null };
    expect(downstreamMcpConnectorCreateInputSchema.parse({ metadata, configuration }).metadata.capability_description).toBe('Search customer records');
    expect(downstreamMcpConnectorConfigurationInputSchema.safeParse({ endpoint_url: 'bad', auth_mode: 'none', bearer_token: null }).success).toBe(false);
    expect(downstreamMcpConnectorCreateInputSchema.safeParse({ metadata: { ...metadata, capability_description: 'x'.repeat(301) }, configuration }).success).toBe(false);
    expect(downstreamMcpConnectorCreateInputSchema.safeParse({ metadata: { ...metadata, capability_description: 'Search\u0085records' }, configuration }).success).toBe(false);
  });

  test.each([
    { metadata: null },
    { metadata: {} },
    { metadata: { display_name: 17 } },
    { metadata: { display_name: 'Accounting', bearer_token: 'secret' } },
    { metadata: { public_path: '/mcp' } },
    { expected_revision: 'a'.repeat(64) }
  ])('rejects invalid downstream save fields %j', (fields): void => {
    const configuration = { endpoint_url: 'https://one.test/mcp', auth_mode: 'none', bearer_token: null };
    expect(downstreamMcpConfigurationChangesSchema.safeParse({ configuration, ...fields }).success).toBe(false);
  });

  test('rejects exposed credential material in responses', () => {
    expect(() => downstreamMcpConnectorSchema.parse({ connector_id: 'one', display_name: 'One', tool_name_prefix: 'One', capability_description: 'Search records', endpoint_url: 'https://one.test/mcp', auth_mode: 'static_bearer', credential_configured: true, publication_status: 'unpublished', health: { status: 'unknown', checked_at: null, reason: null }, bearer_token: 'secret' })).toThrow();
  });

  test('accepts blank bearer token for update retention', () => {
    expect(downstreamMcpConnectorConfigurationInputSchema.parse({ endpoint_url: 'https://one.test/mcp', auth_mode: 'static_bearer', bearer_token: '' }).bearer_token).toBeNull();
  });

  test.each(['http://example.test/mcp', 'https://user:pass@example.test/mcp', 'https://example.test/mcp#fragment'])(
    'rejects unsafe configuration endpoints: %s', (endpoint_url): void => {
      expect(downstreamMcpConnectorConfigurationInputSchema.safeParse({ endpoint_url, auth_mode: 'none', bearer_token: null }).success).toBe(false);
    }
  );

  test('rejects unknown static token configuration fields', () => {
    expect(downstreamMcpConnectorConfigurationInputSchema.safeParse({ endpoint_url: 'https://one.test/mcp', auth_mode: 'static_bearer', bearer_token: 'secret', header_typ: 'basic' }).success).toBe(false);
  });

  test('accepts only backend-compatible public proxy paths', () => {
    const metadata = { display_name: 'One', tool_name_prefix: 'One', capability_description: 'Search records' };
    const configuration = { endpoint_url: 'https://one.test/mcp', auth_mode: 'none' as const, bearer_token: null };
    expect(downstreamMcpConnectorCreateInputSchema.safeParse({ metadata: { ...metadata, public_path: '/mcp/proxies/one' }, configuration }).success).toBe(true);
    expect(downstreamMcpConnectorCreateInputSchema.safeParse({ metadata: { ...metadata, public_path: '/mcp/one' }, configuration }).success).toBe(false);
    expect(downstreamMcpConnectorCreateInputSchema.safeParse({ metadata: { ...metadata, public_path: '/mcp/proxies/health' }, configuration }).success).toBe(false);
    expect(downstreamMcpConnectorCreateInputSchema.safeParse({ metadata: { ...metadata, public_path: `/mcp/proxies/${'a'.repeat(64)}` }, configuration }).success).toBe(false);
  });


  test('list and get parse distinct strict contracts while detail retains detail fields', () => {
    const summary = { connector_id: 'one', display_name: 'One', icon_url: '', auth_mode: 'none' as const, authorization_mode: 'shared' as const, publication_status: 'unpublished', health: { status: 'unknown', checked_at: null, reason: null } };
    const detail = { ...summary, tool_name_prefix: 'One', capability_description: 'Search records', base_capability_description: 'Search records', effective_capability_description: 'Search records', capability_description_override: { state: 'system' as const, revision: 0 }, endpoint_url: 'https://one.test/mcp', public_path: '/mcp/proxies/one', public_url: 'https://agent.test/mcp/proxies/one', header_type: 'bearer' as const, custom_header_name: null, credential_configured: false };
    expect(downstreamMcpConnectorSummarySchema.parse(summary)).toEqual(summary);
    expect(downstreamMcpConnectorSummarySchema.safeParse(detail).success).toBe(false);
    expect(downstreamMcpConnectorSchema.parse(detail)).toMatchObject({ endpoint_url: 'https://one.test/mcp', capability_description: 'Search records' });
    expect(downstreamMcpConnectorSummarySchema.parse({ ...summary, auth_mode: 'oauth' }).auth_mode).toBe('oauth');
  });
});
