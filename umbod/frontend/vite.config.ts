import adapter from '@sveltejs/adapter-static';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';
import { sveltekit } from '@sveltejs/kit/vite';
import { defineConfig } from 'vitest/config';

const markdownDomTests = 'src/lib/components/files/preview/{file-preview,markdown-preview,mermaid-renderer}.dom.test.ts';

export default defineConfig({
  plugins: [sveltekit({
    preprocess: vitePreprocess(),
    adapter: adapter({ fallback: '200.html' })
  })],
  test: {
    pool: 'threads',
    vmMemoryLimit: '256MB',
    projects: [
      {
        extends: true,
        test: {
          name: 'unit',
          pool: 'vmThreads',
          include: ['src/**/*.{test,spec}.{js,ts}'],
          exclude: ['src/**/*.dom.test.ts']
        }
      },
      {
        extends: true,
        resolve: { conditions: ['browser'] },
        test: {
          name: 'dom',
          environment: 'happy-dom',
          include: ['src/**/*.dom.test.ts'],
          exclude: [markdownDomTests]
        }
      },
      {
        extends: true,
        resolve: { conditions: ['browser'] },
        test: {
          name: 'markdown-dom',
          environment: 'jsdom',
          include: [markdownDomTests]
        }
      }
    ],
    coverage: {
      provider: 'v8',
      include: ['src/**/*.{js,ts,svelte}'],
      exclude: [
        'src/**/*.{test,spec}.{js,ts}',
        'src/**/*.test-support.{js,ts}',
        'src/**/test-fixtures.{js,ts}',
        'src/**/*test-helper.{js,ts}',
        'src/**/*.d.ts'
      ],
      reporter: ['text', 'lcov']
    }
  }
});
