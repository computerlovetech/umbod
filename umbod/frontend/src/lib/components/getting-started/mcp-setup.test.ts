import { render } from 'svelte/server';
import { expect, test } from 'vitest';
import McpSetupGuide from './McpSetupGuide.svelte';
import { InstallationWizardState } from './installation-wizard-state.svelte';

test('renders the initial wizard step without an eager install or a second page heading', (): void => {
  const wizard = new InstallationWizardState(() => 'https://site.test/api/install/v1', () => undefined, {
    writeText: async (): Promise<void> => {}
  });
  const { body } = render(McpSetupGuide, { props: { wizard } });
  expect(body).not.toContain('<h1');
  expect(body).toContain('aria-label="Installer steps"');
  expect(body).toContain('aria-current="step"');
  expect(body).toContain('Choose your platform');
  expect(body).toContain('Review and install');
  for (const platform of ['macOS', 'Linux', 'Windows']) expect(body).toContain(platform);
  expect(body).not.toContain('install.sh');
});
