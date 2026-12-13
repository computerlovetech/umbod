import { mount, tick, unmount } from 'svelte';
import { expect, test, vi } from 'vitest';
import { McpHandoff } from './mcp-handoff.js';
import McpEndpointSetupWizard from './McpEndpointSetupWizard.svelte';
import { McpEndpointSetupState } from './mcp-endpoint-setup-state.svelte';

function button(target: HTMLElement, label: string): HTMLButtonElement {
  const control = [...target.querySelectorAll('button')].find((item) => item.textContent?.trim() === label);
  if (!control) throw new Error(`Missing button: ${label}`);
  return control;
}

test('a handoff opens at the editable endpoint and can be cancelled without probing', async (): Promise<void> => {
  const endpoint = 'https://provider.test/mcp';
  const id = 'a227e0c3-bcd1-4f4a-b43f-1f13738250be';
  const cancelled = { status: 'needs_attention', reason: 'cancelled' };
  const cancel = vi.fn().mockResolvedValue(cancelled);
  const finish = vi.fn();
  const handoff = new McpHandoff({ get: vi.fn(), cancel }, finish);
  const checkAccess = vi.fn();
  const state = new McpEndpointSetupState({
    api: () => ({ search: vi.fn(), checkAccess }), personalAvailable: () => true, accessLost: vi.fn(), complete: vi.fn()
  }, handoff.wizard({
    status: 'waiting_for_user', setup_id: id, operation: 'create', connector_id: '', authentication: { auth_type: 'unspecified' }, credential_action: 'preserve', credential_configured: false, endpoint_url: endpoint, display_name: 'Acme',
    capability_description: 'Search projects', tool_name_prefix: 'Project_Kit', public_path: '/mcp/proxies/work-tools', expires_at: '2099-10-10T12:00:00Z'
  }));
  const target = document.createElement('div');
  document.body.append(target);
  const wizard = mount(McpEndpointSetupWizard, { target, props: { state, close: vi.fn() } });
  try {
    await tick();
    expect(target.textContent).toContain('Acme');
    expect(target.textContent).toContain('Search projects');
    expect(target.textContent).not.toContain('Back');
    expect(button(target, 'Check access').disabled).toBe(false);
    const url = target.querySelector<HTMLInputElement>('[name="endpointUrl"]');
    if (!url) throw new Error('Missing endpoint field');
    expect(url.value).toBe(endpoint);
    url.value = 'https://other.test/mcp';
    url.dispatchEvent(new Event('input', { bubbles: true }));
    expect(state.endpointUrl).toBe(url.value);
    button(target, 'Cancel setup').click();
    await vi.waitFor(() => expect(finish).toHaveBeenCalledExactlyOnceWith(cancelled));
    expect(cancel).toHaveBeenCalledExactlyOnceWith(id, expect.any(AbortSignal));
    expect(checkAccess).not.toHaveBeenCalled();
  } finally {
    await unmount(wizard);
    target.remove();
  }
});

test('closing unverified access clears its selection and disables continuation', async (): Promise<void> => {
  const state = new McpEndpointSetupState({
    api: () => ({
      search: vi.fn(),
      checkAccess: async () => ({
        anonymous_initialization: { kind: 'anonymous_access_rejected', status_code: 401 },
        oauth: { kind: 'oauth_not_confirmed' }
      })
    }),
    personalAvailable: () => true,
    accessLost: vi.fn(),
    complete: vi.fn()
  });
  state.openManual();
  state.changeManualUrl('https://mcp.example.com/mcp');
  await state.checkAccess();

  const target = document.createElement('div');
  document.body.append(target);
  const wizard = mount(McpEndpointSetupWizard, { target, props: { state, close: vi.fn() } });
  try {
    await tick();
    const disclosure = button(target, 'Unverified access methods');
    const next = button(target, 'Next: Configure');
    const unverifiedChoice = (): HTMLInputElement | null => target.querySelector('.unverified-choices input');
    expect(disclosure.getAttribute('aria-expanded')).toBe('false');
    expect(unverifiedChoice()).toBeNull();
    expect(next.disabled).toBe(true);

    disclosure.click();
    await tick();
    expect(disclosure.getAttribute('aria-expanded')).toBe('true');
    const choice = unverifiedChoice();
    if (!choice) throw new Error('Missing unverified access option');
    choice.click();
    await tick();
    expect(next.disabled).toBe(false);

    choice.focus();
    disclosure.click();
    await tick();
    expect(disclosure.getAttribute('aria-expanded')).toBe('false');
    expect(unverifiedChoice()).toBeNull();
    expect(next.disabled).toBe(true);
    expect(document.activeElement).toBe(disclosure);

    disclosure.click();
    await tick();
    expect(unverifiedChoice()?.checked).toBe(false);
  } finally {
    await unmount(wizard);
    target.remove();
  }
});
