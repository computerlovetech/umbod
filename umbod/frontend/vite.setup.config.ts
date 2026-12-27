import { defineConfig, type UserConfig } from 'vite';
import { svelte } from '@sveltejs/vite-plugin-svelte';
import { viteSingleFile } from 'vite-plugin-singlefile';

export default defineConfig(({ mode }): UserConfig => {
  const subdirectory = mode === 'deletion-review' ? 'browser' : mode === 'upload' ? 'upload' : '';
  return {
    root: `src/standalone/${subdirectory}`,
    publicDir: false,
    plugins: [svelte({ configFile: false }), viteSingleFile()],
    build: {
      outDir: subdirectory ? `../../../build/connector-${mode}` : '../../build/connector-setup',
      emptyOutDir: true,
      modulePreload: false,
      rolldownOptions: mode === 'upload'
        ? { output: { minify: { compress: { dropConsole: true } } } }
        : { treeshake: { manualPureFunctions: ['console.debug'] } }
    }
  };
});
