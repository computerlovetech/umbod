import { mount, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
import McpSetupFields from './McpSetupFields.svelte';
import NativeSetupField from './NativeSetupField.svelte';
import PortableSetupTarget from './PortableSetupTarget.svelte';

const components: ReturnType<typeof mount>[] = [];

afterEach(async (): Promise<void> => {
  await Promise.all(components.splice(0).map((component) => unmount(component)));
  document.body.replaceChildren();
});

function edit(name: string, value: string): void {
  const input = document.querySelector<HTMLInputElement>(`input[name="${name}"]`);
  if (!input) throw new Error(`Missing ${name}`);
  input.value = value;
  input.dispatchEvent(new Event('input', { bubbles: true }));
}

test('a host can collect edited MCP metadata without credentials or approval controls', (): void => {
  const form = document.createElement('form');
  const target = document.createElement('div');
  form.append(target);
  document.body.append(form);
  const details = {
    display_name: 'Search', tool_name_prefix: 'search', public_path: '/mcp/search',
    capability_description: 'Find documents', endpoint_url: 'https://example.org/mcp'
  };
  const onEndpointInput = vi.fn();
  components.push(mount(McpSetupFields, { target, props: { details, endpointLocked: false, onEndpointInput } }));
  expect(onEndpointInput).not.toHaveBeenCalled();
  const endpoint_url = 'https://new.example.org/mcp';
  edit('endpoint_url', endpoint_url);
  expect(onEndpointInput).toHaveBeenCalledOnce();
  expect(Object.fromEntries(new FormData(form))).toEqual({ ...details, endpoint_url });
  expect(form.querySelector('button, input[type=password]')).toBeNull();
});

test('native controls forward edits and never render secret settings', (): void => {
  const change = vi.fn();
  for (const secret of [true, false]) {
    const field = { name: secret ? 'key' : 'region', type: 'string', required: true, secret };
    components.push(mount(NativeSetupField, {
      target: document.body, props: { field, label: field.name, value: '', message: '', change }
    }));
  }
  expect(document.querySelectorAll('input')).toHaveLength(1);
  edit('region', 'West');
  expect(change).toHaveBeenCalledExactlyOnceWith('West');
});

test('portable targets allow destination edits without mounting token fields', (): void => {
  const origin = 'https://example.org';
  const changeOrigin = vi.fn();
  components.push(mount(PortableSetupTarget, {
    target: document.body,
    props: {
      proposal: { target_id: 'search', description: 'Search', origin, action: 'replace', authentication_type: 'bearer' },
      requirement: 'bearer',
      target: {
        origin, destination: origin, allowed: ['bearer'], authenticationType: 'bearer',
        originInvalid: false, authenticationInvalid: false, changeOrigin, changeAuthentication: vi.fn()
      }
    }
  }));
  expect(document.body.textContent).toContain('Saving will replace');
  expect(document.querySelector('input[type=password]')).toBeNull();
  edit('origin', 'https://new.example.org');
  expect(changeOrigin).toHaveBeenCalledExactlyOnceWith('https://new.example.org');
});
