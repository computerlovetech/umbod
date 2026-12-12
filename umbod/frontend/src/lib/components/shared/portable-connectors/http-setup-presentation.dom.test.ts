import { mount, unmount } from 'svelte';
import { expect, test } from 'vitest';
import HttpSetupProposal from './HttpSetupProposal.svelte';
import HttpSetupStatus from './HttpSetupStatus.svelte';

test('renders complete nonsecret review and outcome outside the workspace without requesting a credential', async (): Promise<void> => {
  const target = document.createElement('div');
  target.style.width = '200px';
  const origin = 'https://a-long-destination-name.under-a-long-subdomain.example';
  const proposal = mount(HttpSetupProposal, { target, props: { proposal: {
    connectorName: 'Listings', connectorId: 'connector', revisionId: 'revision',
    target: 'listings', purpose: 'Read public listings', origin, authentication: 'bearer'
  } } });
  const status = mount(HttpSetupStatus, { target, props: { status: { kind: 'opening' } } });
  try {
    expect(target.querySelector('section')?.textContent).toContain(origin);
    expect(target.querySelector('[role="status"]')?.textContent).toContain('Opening connector');
    expect(target.querySelector('form, input, a, button')).toBeNull();
  } finally {
    await unmount(proposal);
    await unmount(status);
  }
});
