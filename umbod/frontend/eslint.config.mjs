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
  {
    files: ['**/*.svelte', '**/*.svelte.ts'],
    languageOptions: {
      parserOptions: { parser: ts.parser, svelteConfig },
    },
  },
);
