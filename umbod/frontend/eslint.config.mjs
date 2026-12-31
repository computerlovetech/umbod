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

const adminPatterns = [adminBoundary, {
  regex: '/(?:ScrollableToolCatalog|ToolCard)\\.svelte$',
  message: 'Use admin/tools/ToolCatalog.svelte for connector tools. Add controls and details through its snippets.',
}];

const permissionTestFiles = ['**/*.{test,spec,test-support}.*'];
const dependency = 'Keep credential directories in picker composition';
const dispatch = 'Use administration and domain policy, not recipient kinds';
const recipientKind = 'MemberExpression[property.name=kind]:matches([object.name=/^(target|picker|recipient)$/], [object.property.name=/^(target|picker|recipient)$/])';
const permissionRestrictions = [
  {
    selector: ':matches(ImportDeclaration, ExportNamedDeclaration, ExportAllDeclaration, ImportExpression)[source.value=/agent-tokens|agent-id-segment/]',
    message: dependency
  },
  { selector: 'MemberExpression[property.name=agentTokens]', message: dependency },
  {
    selector: String.raw`TemplateElement[value.raw=/permissions\u002ftargets\u002f[a-z][a-z0-9_]*\u002f/], Literal[value=/permissions\u002ftargets\u002f[a-z][a-z0-9_]*\u002f/]`,
    message: dispatch
  },
  {
    selector: `BinaryExpression:has(> ${recipientKind}):has(> Literal), SwitchStatement > ${recipientKind}.discriminant`,
    message: dispatch
  },
  {
    selector: 'BinaryExpression:has(> Identifier[name=/^(targetKind|recipientKind|kind)$/]):has(> Literal[value=/^(agent|service|user)$/])',
    message: dispatch
  }
];

export const boundaries = defineConfig(
  ...[
    ...[
      { layer: 'primitives', allowed: 'primitives' },
      { layer: 'patterns', allowed: 'primitives|patterns' },
      { layer: 'domains', allowed: 'primitives|patterns|domains' },
    ].map(({ layer, allowed }) => ({
      files: [`src/lib/components/${layer}/**/*.{ts,svelte}`],
      ignores: [],
      restrictions: [],
      patterns: [
        {
          regex: String.raw`(?:^|/)\.\./`,
          message: 'Use #lib/ for cross-folder imports so component boundaries are explicit.',
        },
        {
          regex: String.raw`^(?:\$app/(?!types$)|(?:#lib|\$lib|src/lib)/(?!(?:styles/|components/(?:${allowed})/${layer === 'domains' ? '|sdk-http\\.js$' : ''})))`,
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
      patterns: adminPatterns,
    },
    {
      files: ['src/lib/components/admin/group-permissions/**/*.{ts,svelte}', 'src/lib/components/admin/filesystem/NamespacePermissions.svelte'],
      ignores: ['src/lib/components/admin/group-permissions/target-pickers.ts', ...permissionTestFiles],
      patterns: adminPatterns,
      restrictions: permissionRestrictions,
    },
    {
      files: ['src/lib/admin/permission-targets*.ts', 'src/routes/admin/access/permissions/**/*.{ts,svelte}'],
      ignores: permissionTestFiles,
      patterns: [],
      restrictions: permissionRestrictions,
    },
    {
      files: ['src/lib/components/dashboard/**/*.{ts,svelte}'],
      ignores: [],
      patterns: [{
        regex: '/admin/(?!infrastructure/)',
        message: 'Keep administration views and models out of the dashboard. Compose shared domain presenters instead.',
      }],
    },
  ].map(({ files, ignores, patterns, restrictions = [] }) => defineConfig({
    files,
    ignores,
    rules: {
      'no-restricted-imports': ['error', { patterns }],
      'no-restricted-syntax': ['error', ...patterns.map(({ regex, message }) => ({
        selector: `ImportExpression[source.value=/${regex.replaceAll('/', '\\u002f')}/]`,
        message,
      })), ...restrictions],
    },
  })),
);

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
  ...boundaries,
  {
    files: ['**/*.svelte', '**/*.svelte.ts'],
    languageOptions: {
      parserOptions: { parser: ts.parser, svelteConfig },
    },
  },
);
