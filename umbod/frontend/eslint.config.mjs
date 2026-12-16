import js from '@eslint/js';
import { loadConfig } from '@sveltejs/load-config';
import { defineConfig, globalIgnores } from 'eslint/config';
import svelte from 'eslint-plugin-svelte';
import globals from 'globals';
import ts from 'typescript-eslint';

const loadedSvelteConfig = await loadConfig(import.meta.dirname, { traverse: false });
if (!loadedSvelteConfig || !('config' in loadedSvelteConfig)) {
  throw new Error('Unable to load the frontend Svelte configuration', {
    cause: loadedSvelteConfig?.error,
  });
}
const svelteConfig = loadedSvelteConfig.config;

const adminBoundary = {
  regex: '/dashboard/',
  message: 'Keep dashboard views out of administration. Compose shared domain presenters instead.',
};

export default defineConfig(
  globalIgnores(['.svelte-kit/', 'build/', 'coverage/']),
  js.configs.recommended,
  {
    languageOptions: {
      globals: { ...globals.browser, ...globals.node },
    },
  },
  {
    files: ['**/*.ts', '**/*.svelte'],
    extends: [ts.configs.recommendedTypeChecked],
    languageOptions: {
      parserOptions: {
        extraFileExtensions: ['.svelte'],
        project: './tsconfig.lint.json',
        tsconfigRootDir: import.meta.dirname,
      },
    },
  },
  svelte.configs.recommended,
  ...[
    ...[
      { layer: 'primitives', allowed: 'primitives' },
      { layer: 'patterns', allowed: 'primitives|patterns' },
      { layer: 'domains', allowed: 'primitives|patterns|domains' },
    ].map(({ layer, allowed }) => ({
      files: [`src/lib/components/${layer}/**/*.{ts,svelte}`],
      ignores: [],
      patterns: [
        {
          regex: String.raw`(?:^|/)\.\./`,
          message: 'Use #lib/ for cross-folder imports so component boundaries are explicit.',
        },
        {
          regex: String.raw`^(?:\$app/(?!types$)|(?:#lib|\$lib|src/lib)/(?!(?:styles/|components/(?:${allowed})/${layer === 'domains' ? '|portable-http\\.js$' : ''})))`,
          message: `${layer} may use ${allowed.split('|').join(', ')} and shared styles. Supply actor data and actions through props.`,
        },
      ],
    })),
    {
      files: ['src/lib/components/admin/tools/**/*.{ts,svelte}'],
      ignores: [],
      patterns: [adminBoundary],
    },
    {
      files: ['src/lib/components/admin/**/*.{ts,svelte}'],
      ignores: ['src/lib/components/admin/tools/**'],
      patterns: [adminBoundary, {
        regex: '/(?:ScrollableToolCatalog|ToolCard)\\.svelte$',
        message: 'Use admin/tools/ToolCatalog.svelte for connector tools. Add controls and details through its snippets.',
      }],
    },
    {
      files: ['src/lib/components/dashboard/**/*.{ts,svelte}'],
      ignores: [],
      patterns: [{
        regex: '/admin/(?!infrastructure/)',
        message: 'Keep administration views and models out of the dashboard. Compose shared domain presenters instead.',
      }],
    },
  ].map(({ files, ignores, patterns }) => defineConfig({
    files,
    ignores,
    rules: {
      'no-restricted-imports': ['error', { patterns }],
      'no-restricted-syntax': ['error', ...patterns.map(({ regex, message }) => ({
        selector: `ImportExpression[source.value=/${regex.replaceAll('/', '\\u002f')}/]`,
        message,
      }))],
    },
  })),
  {
    files: ['**/*.svelte', '**/*.svelte.ts'],
    languageOptions: {
      parserOptions: { parser: ts.parser, svelteConfig },
    },
  },
);
