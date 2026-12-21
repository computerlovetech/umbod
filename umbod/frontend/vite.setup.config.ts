import { defineConfig, type UserConfig } from 'vite';
import { svelte } from '@sveltejs/vite-plugin-svelte';
import { viteSingleFile } from 'vite-plugin-singlefile';

export default defineConfig(({ mode }): UserConfig => {
  const browser = mode === 'deletion-review';
  return {
    root: browser ? 'src/standalone/browser' : 'src/standalone',
    publicDir: false,
    plugins: [svelte({ configFile: false }), viteSingleFile()],
    build: {
      outDir: browser ? '../../../build/connector-deletion-review' : '../../build/connector-setup',
      emptyOutDir: true,
      modulePreload: false,
      rolldownOptions: { treeshake: { manualPureFunctions: ['console.debug'] } }
    }
  };
});
