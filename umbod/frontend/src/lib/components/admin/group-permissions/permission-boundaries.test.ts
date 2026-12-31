import { Linter } from 'eslint';
import svelte from 'eslint-plugin-svelte';
import ts from 'typescript-eslint';
import { describe, expect, test } from 'vitest';
import { boundaries } from '../../../../../eslint.config.mjs';

const editor = 'src/lib/components/admin/group-permissions';
const dependency = 'Keep credential directories in picker composition';
const dispatch = 'Use administration and domain policy, not recipient kinds';
const linter = new Linter();

function violations(source: string, file: string): string[] {
  const editors = ['**/*.ts', '**/*.svelte'];
  return linter.verify(source, [
    { files: editors, languageOptions: { parser: ts.parser } },
    ...svelte.configs.base,
    {
      files: editors,
      languageOptions: { parserOptions: { parser: ts.parser } }
    },
    ...boundaries
  ], { filename: file }).map((issue) => issue.message);
}

describe('permission editor dependencies', () => {
  test.each([
    [`${editor}/editor.ts`, "import type { AgentTokens as Directory } from '#lib/admin/agent-tokens/port.js';", dependency],
    [`${editor}/editor.ts`, "import('#lib/admin/agent-id-segment.js')", dependency],
    ['src/lib/components/admin/filesystem/NamespacePermissions.svelte', '<script>api.agentTokens.list()</script>', dependency],
    ['src/lib/admin/permission-targets-api.ts', 'const path = `/admin/permissions/targets/robot/${id}`', dispatch],
    ['src/routes/admin/access/permissions/connectors/+page.ts', "switch (item.target.kind) { case 'robot': break; }", dispatch],
    [`${editor}/editor.ts`, "'robot' === recipient.kind", dispatch],
    [`${editor}/editor.ts`, "targetKind === 'user'", dispatch],
    [`${editor}/editor.svelte`, "{#if target.kind === 'agent'}Edit{/if}", dispatch]
  ])('detects %s: %s', (file, source, message): void => {
    expect(violations(source, file)).toEqual([message]);
  });

  test('picker composition and fixtures may access credential directories', (): void => {
    expect(violations('api.agentTokens.list()', `${editor}/target-pickers.ts`)).toEqual([]);
    expect(violations('api.agentTokens.list()', `${editor}/editor.test.ts`)).toEqual([]);
  });

  test('identity matching, administration contracts and capability kinds remain valid', (): void => {
    expect(violations(`
      target.kind === response.target.kind;
      picker.administration === 'replacement';
      capability.kind === 'tool';
      const path = \`/admin/permissions/targets/\${kind}/\${id}\`;
    `, `${editor}/editor.ts`)).toEqual([]);
  });
});
