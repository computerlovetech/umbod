import { execFile } from 'node:child_process';
import { mkdtemp, readdir, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { promisify } from 'node:util';
import { expect, test } from 'vitest';

test.each(['build:setup', 'build:deletion-review'])('%s produces a single self-contained review document', async (script): Promise<void> => {
  const output = await mkdtemp(join(tmpdir(), 'umbod-standalone-'));
  try {
    await promisify(execFile)('bun', ['run', script, '--outDir', output], {
      env: { ...process.env, NODE_ENV: 'production' }
    });
    expect(await readdir(output)).toEqual(['index.html']);
    const html = await readFile(join(output, 'index.html'), 'utf8');
    expect(html).toContain('<script type="module"');
    expect(html).toContain('<meta name="umbod-connector-deletion-review-v1" content="enabled" />');
    expect(html).toContain('/admin/connector-deletion-reviews');
    expect(html).toContain('<meta name="umbod-action-review-v5" content="enabled" />');
    expect(html).toContain('/admin/action-reviews');
    expect(html).toContain('/decision');
    expect(html).toContain('delete_portable_target_binding');
    expect(html).not.toContain('save_portable_bindings');
    expect(html).toContain('<meta name="umbod-personal-oauth-review-v2" content="enabled" />');
    expect(html).toContain('/admin/connector-proposals');
    expect(html).toContain('/admin/connectors/mcp/personal-oauth');
    expect(html).not.toMatch(/<script[^>]+\bsrc=|<link[^>]+\bhref=|\/_app\/|__sveltekit|app-config\.json/);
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
