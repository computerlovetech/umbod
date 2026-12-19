import { mount, unmount } from 'svelte';
import { expect, test } from 'vitest';
import PortableSetupProposal from './PortableSetupProposal.svelte';
import PortableSetupStatus from './PortableSetupStatus.svelte';

test('renders complete nonsecret review and outcome outside the workspace without requesting a credential', async (): Promise<void> => {
  const target = document.createElement('div');
  target.style.width = '200px';
  const proposal = mount(PortableSetupProposal, { target, props: { proposal: {
    connectorName: 'Listings', connectorId: 'connector', revisionId: 'revision',
    hasTargets: false
  } } });
  const status = mount(PortableSetupStatus, { target, props: { status: { kind: 'opening' } } });
  try {
    expect(target.querySelector('section')?.textContent).toContain('Listings');
    expect(target.textContent).not.toContain('service not verified');
    expect(target.querySelector('[role="status"]')?.textContent).toContain('Opening connector');
    expect(target.querySelector('form, input, a, button')).toBeNull();
  } finally {
    await unmount(proposal);
    await unmount(status);
  }
});
