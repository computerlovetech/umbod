import { mount, tick, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
import SetupApp from './SetupApp.svelte';
import { SetupSession } from './setup-session.svelte.js';
import { setupResponse, setupRequest, type Proposal, type SetupHost } from './setup-host.js';

const id = 'c49f180c-d1fc-42a4-8583-38bdec2f9f42';
const pin = { connector_id: '3617ca15-aa9a-41f9-870c-2e09348f3872', active_revision_id: '4db7e471-83df-484d-b238-adf9f5873e25' };
const request = { id, url: `http://localhost:3010/setup/${id}`, sdk: true };
const proposal: Proposal = {
  ...pin, published: false, status: 'waiting_for_user', connector_name: 'Search', expires_at: '2099-12-01T10:00:00Z',
  http_targets: [], configuration: { region: 'Europe' },
  configuration_fields: [{ name: 'region', label: 'Region', type: 'string', min_length: 1, max_length: 30, choices: [], required: true }]
};

const credentialProposal: Proposal = {
  ...proposal,
  http_targets: [{
    target_id: 'search', description: 'Search', origin: 'https://search.example',
    authentication_type: 'bearer', action: 'configure', token_headers: {}
  }]
};

let component: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
});

function button(label: string): HTMLButtonElement {
  const match = Array.from(document.querySelectorAll('button')).find((node) => node.textContent.trim() === label);
  if (!match) throw new Error(`Missing ${label}`);
  return match;
}

async function start(initial: Proposal = proposal): Promise<{
  execute: ReturnType<typeof vi.fn<SetupHost['execute']>>;
  open: ReturnType<typeof vi.fn<SetupHost['open']>>;
}> {
  const execute = vi.fn<SetupHost['execute']>().mockResolvedValueOnce(setupResponse(initial, initial.configuration));
  const open = vi.fn<SetupHost['open']>().mockResolvedValue(true);
  const session = new SetupSession(request, { execute, open });
  component = mount(SetupApp, { target: document.body, props: { session } });
  await vi.waitFor(() => expect(document.body.textContent).toContain('Search'));
  return { execute, open };
}

test('only accepts matching setup handoffs and rejects insecure remote URLs', (): void => {
  function parse(url: string): ReturnType<typeof setupRequest> {
    return setupRequest({ result: { operation: 'prepare_connector_setup', result: {
      setup_id: id, review_url: url, status: 'waiting_for_user'
    } } });
  }
  expect(parse(request.url)).toEqual(request);
  expect(parse(` ${request.url}`)).toBeUndefined();
  expect(parse(`${request.url} `)).toBeUndefined();
  expect(parse(`https://umbod.example/other/../setup/${id}`)).toBeUndefined();
  expect(parse(`https://umbod.example\\setup/${id}`)).toBeUndefined();
  expect(parse(`https://um\tbod.example/setup/${id}`)).toBeUndefined();
  expect(parse(`${request.url}?`)).toBeUndefined();
  expect(parse(`${request.url}#`)).toBeUndefined();
  expect(parse(`https://user@umbod.example/setup/${id}`)).toBeUndefined();
  expect(parse(`https://umbod.example/setup/unknown/${id}`)).toBeUndefined();
  expect(parse(`https://umbod.example/setup/mcp/${id}`)?.sdk).toBe(false);
  expect(parse(`http://umbod.example/setup/${id}`)).toBeUndefined();
  expect(parse(`https://umbod.example/setup/${pin.connector_id}`)).toBeUndefined();
  expect(parse(`javascript:alert(1)`)).toBeUndefined();
  expect(setupRequest({ result: { operation: 'update_connector_configuration' } })).toBeUndefined();
});

test('prefill only accepts settings delivered through app metadata', (): void => {
  expect(setupResponse(proposal, undefined)).toBeUndefined();
  expect(setupResponse(proposal, { region: 'West' })).toEqual({ ...proposal, configuration: { region: 'West' } });
});

test('a live update ends with the settings receipt, never another publication action', async (): Promise<void> => {
  const { execute } = await start({ ...proposal, published: true });
  expect(document.body.textContent).toContain('stay published');
  expect(setupResponse({ ...proposal, published: undefined }, {})).toBeUndefined();
  expect(setupResponse({ status: 'ready', ...pin }, {})).toBeUndefined();
  execute.mockResolvedValueOnce(setupResponse({ status: 'ready', published: true, ...pin }, {}));
  button('Save settings').click();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Connector settings saved.'));
  expect(document.body.textContent).not.toContain('Publish connector');
  expect(execute).toHaveBeenCalledTimes(2);
});

test('keeps typed settings from private metadata when approving in the app', async (): Promise<void> => {
  const configuration = { count: 0, enabled: false, ratio: 0.125, note: '' };
  const { execute } = await start({
    ...proposal, configuration, configuration_fields: [
      { name: 'count', label: 'Count', type: 'integer', required: true, minimum: 0, choices: [] },
      { name: 'enabled', label: 'Enabled', type: 'boolean', required: true, choices: [] },
      { name: 'ratio', label: 'Ratio', type: 'number', required: false, choices: [0.125, 0.5] },
      { name: 'note', label: 'Note', type: 'string', required: false, min_length: 0, max_length: 10, choices: [] }
    ]
  });
  expect(button('Clear Note value')).toBeDefined();
  execute.mockResolvedValueOnce({ status: 'ready', published: true, ...pin });
  button('Save settings').click();
  await vi.waitFor(() => expect(execute).toHaveBeenLastCalledWith(id, { action: 'save', ...pin, configuration }, expect.any(AbortSignal)));
});

test('settings save and publication require separate actions for the reviewed pin', async (): Promise<void> => {
  const { execute } = await start();
  const region = document.querySelector<HTMLInputElement>('input[name=region]');
  if (!region) throw new Error('Missing setting');
  expect(region.value).toBe('Europe');
  region.value = 'Americas';
  region.dispatchEvent(new Event('input', { bubbles: true }));
  execute.mockResolvedValueOnce({ status: 'ready', published: false, ...pin });
  button('Save settings').click();
  await vi.waitFor(() => expect(button('Publish connector')).toBeDefined());
  expect(execute).toHaveBeenCalledTimes(2);
  expect(execute).toHaveBeenLastCalledWith(id, { action: 'save', ...pin, configuration: { region: 'Americas' } }, expect.any(AbortSignal));
  execute.mockResolvedValueOnce({ status: 'published', ...pin });
  button('Publish connector').click();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Connector published.'));
  expect(execute).toHaveBeenLastCalledWith(id, { action: 'publish', ...pin }, expect.any(AbortSignal));
});

test('credentials stay in the browser and finishing does not publish', async (): Promise<void> => {
  const { execute, open } = await start(credentialProposal);
  expect(document.querySelector('input')).toBeNull();
  button('Open secure setup').click();
  expect(open).toHaveBeenCalledWith(request.url);
  execute.mockResolvedValueOnce({ status: 'ready', published: false, ...pin });
  button('Check status').click();
  await vi.waitFor(() => expect(button('Finish without publishing')).toBeDefined());
  button('Finish without publishing').click();
  await tick();
  expect(execute.mock.calls.map((call) => call[1].action)).toEqual(['review', 'review']);
  expect(document.body.textContent).not.toContain('Publish connector');
});

test('a failed secure handoff does not suggest a link in the conversation', async (): Promise<void> => {
  const { open } = await start(credentialProposal);
  open.mockResolvedValueOnce(false);
  button('Open secure setup').click();
  await vi.waitFor(() => expect(document.querySelector('[role="alert"]')?.textContent).toContain('Could not open secure setup'));
  expect(document.body.textContent).not.toContain('conversation');
  expect(button('Open secure setup')).toBeDefined();
  expect(button('Check status')).toBeDefined();
});

test('MCP setup lets the user reopen the same handoff after a failed open', async (): Promise<void> => {
  const url = `https://umbod.example/setup/mcp/${id}`;
  const open = vi.fn<SetupHost['open']>().mockResolvedValueOnce(false).mockResolvedValueOnce(true);
  const execute = vi.fn<SetupHost['execute']>();
  const session = new SetupSession({ id, url, sdk: false }, { open, execute });
  component = mount(SetupApp, { target: document.body, props: { session } });
  await tick();
  button('Open secure setup').click();
  await vi.waitFor(() => expect(document.querySelector('[role="alert"]')?.textContent).toContain('Could not open secure setup'));
  expect(open).toHaveBeenCalledExactlyOnceWith(url);
  button('Open secure setup').click();
  await vi.waitFor(() => expect(document.querySelector('[role="alert"]')).toBeNull());
  expect(open.mock.calls).toEqual([[url], [url]]);
  expect(execute).not.toHaveBeenCalled();
});

test('stale or unconfirmed saves cannot publish', async (): Promise<void> => {
  const { execute } = await start();
  execute.mockResolvedValueOnce(undefined);
  button('Save settings').click();
  await vi.waitFor(() => expect(button('Check status')).toBeDefined());
  expect(document.body.textContent).not.toContain('Open secure setup');
  execute.mockResolvedValueOnce({ status: 'ready', published: false, ...pin, active_revision_id: id });
  button('Check status').click();
  await vi.waitFor(() => expect(document.body.textContent).toContain('no longer current'));
  expect(document.body.textContent).not.toContain('Publish connector');
});
