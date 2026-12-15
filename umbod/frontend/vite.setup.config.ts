import { defineConfig } from 'vite';
import { svelte } from '@sveltejs/vite-plugin-svelte';
import { viteSingleFile } from 'vite-plugin-singlefile';

export default defineConfig({
  root: 'src/standalone',
  publicDir: false,
  plugins: [svelte({ configFile: false }), viteSingleFile()],
  build: {
    outDir: '../../build/connector-setup',
    emptyOutDir: true,
    modulePreload: false,
    rolldownOptions: { treeshake: { manualPureFunctions: ['console.debug'] } }
  }
});
