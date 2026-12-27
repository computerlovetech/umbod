import { execFile } from 'node:child_process';
import { mkdtemp, readdir, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { promisify } from 'node:util';
import { expect, test } from 'vitest';

test.each(['build:setup', 'build:deletion-review', 'build:upload'])('%s produces a single self-contained document', async (script): Promise<void> => {
  const output = await mkdtemp(join(tmpdir(), 'umbod-standalone-'));
  try {
    await promisify(execFile)('bun', ['run', script, '--outDir', output], {
      env: { ...process.env, NODE_ENV: 'production' }
    });
    expect(await readdir(output)).toEqual(['index.html']);
    const html = await readFile(join(output, 'index.html'), 'utf8');
    expect(html).toContain('<script type="module"');
    expect(html).not.toMatch(/<script[^>]+\bsrc=|<link[^>]+\bhref=|\/_app\/|__sveltekit|app-config\.json/);
    if (script === 'build:upload') {
      const resource = { uri: 'ui://umbod-managed/connector/tool/index.html', mimeType: 'text/html;profile=mcp-app', text: html };
      const event = JSON.stringify({ jsonrpc: '2.0', id: 1, result: { contents: [resource] } });
      expect(Buffer.byteLength(event)).toBeLessThan(512 * 1024);
      expect(html).toContain('ui/initialize');
      expect(html).toContain('Umbod connector upload');
      expect(html).not.toMatch(/console\.|connector_setup_action|__UMBOD_ADMIN_REVIEW_ORIGIN__/);
      return;
    }
    expect(html).toContain('<meta name="umbod-connector-deletion-review-v1" content="enabled" />');
    expect(html).toContain('/admin/connector-deletion-reviews');
    expect(html).toContain('<meta name="umbod-action-review-v5" content="enabled" />');
    expect(html).toContain('/admin/action-reviews');
    expect(html).toContain('/decision');
    expect(html).toContain('delete_sdk_target_binding');
    expect(html).not.toContain('save_sdk_bindings');
    expect(html).toContain('<meta name="umbod-personal-oauth-review-v2" content="enabled" />');
    expect(html).toContain('/admin/connector-proposals');
    expect(html).toContain('/admin/connectors/mcp/personal-oauth');
    if (script === 'build:setup') {
      expect(html.match(/__UMBOD_ADMIN_REVIEW_ORIGIN__/g)).toHaveLength(1);
      expect(html).toContain('connector_setup_action');
      expect(html).toContain('ui/initialize');
    } else {
      expect(html).not.toMatch(/__UMBOD_ADMIN_REVIEW_ORIGIN__|connector_setup_action|ui\/initialize/);
    }
  } finally {
    await rm(output, { recursive: true, force: true });
  }
}, 30_000);
