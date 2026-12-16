import { mount, tick, unmount } from 'svelte';
import { expect, test, vi } from 'vitest';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { personalToolPolicySchema, type PersonalToolCandidate, type PersonalToolPolicy } from '#lib/admin/personal-mcp-servers/domain/tools.js';
import type { PersonalToolAdministration } from '#lib/admin/personal-mcp-servers/tool-administration.js';
import { PersonalToolState } from './personal-tool-state.svelte';
import PersonalToolCatalog from './PersonalToolCatalog.svelte';

function candidate(letter: string, active: boolean): PersonalToolCandidate {
  return {
    fingerprint: letter.repeat(64), activation_status: active ? 'enabled' : 'disabled', available: letter !== 'a',
    contract: {
      identity: { connector_id: 'dinero', downstream_name: 'Draft' },
      title: 'Create draft', description: 'Draft an invoice',
      input_schema: { type: 'object' }, output_schema_status: 'present', output_schema: { type: 'number' },
      annotations: { readOnlyHint: false }, execution: { taskSupport: letter === 'b' ? 'optional' : 'forbidden' }
    }
  };
}

function snapshot(revision: string, ...candidates: PersonalToolCandidate[]): PersonalToolPolicy {
  return personalToolPolicySchema.parse({
    connector_id: 'dinero', revision, candidates,
    tools: candidates.filter((item) => item.activation_status === 'enabled').map((item) => item.contract)
  });
}

function button(target: HTMLElement, label: string): HTMLButtonElement {
  const match = Array.from(target.querySelectorAll('button')).find((item) => item.textContent.trim() === label);
  if (!match) throw new Error(`Missing ${label}`);
  return match;
}

test('discovery adds revisions to one card and activating the pending revision replaces only that tool', async (): Promise<void> => {
  const get = vi.fn<PersonalToolAdministration['get']>()
    .mockResolvedValueOnce(snapshot('unconfigured'))
    .mockResolvedValueOnce(snapshot('one', candidate('a', true), candidate('b', false)));
  const update = vi.fn<PersonalToolAdministration['update']>().mockResolvedValue(snapshot('two', candidate('b', true)));
  const target = document.body;
  const component = mount(PersonalToolCatalog, { target, props: { connectorId: 'dinero', api: { get, update }, locked: false, accessLost: vi.fn() } });
  try {
    await vi.waitFor(() => expect(target.textContent).toContain('connect their account and discover tools first'));
    button(target, 'Reload tools').click();
    await vi.waitFor(() => expect(target.querySelectorAll('article')).toHaveLength(1));
    expect(target.textContent).toContain('Unavailable');
    expect(target.textContent).toContain('Pending');
    for (const key of ['input_schema', 'output_schema', 'annotations', 'execution', 'optional']) expect(target.textContent).toContain(key);
    const toggles = target.querySelectorAll<HTMLInputElement>('input[type=checkbox]');
    expect(Array.from(toggles, (input) => input.checked)).toEqual([true, false]);
    toggles[1].click();
    await tick();
    expect(Array.from(toggles, (input) => input.checked)).toEqual([false, true]);
    button(target, 'Save tools').click();
    await vi.waitFor(() => expect(target.textContent).toContain('All tool changes saved'));
    expect(update).toHaveBeenCalledExactlyOnceWith('dinero', {
      expected_revision: 'one',
      operations: [{ capability_key: 'Draft', fingerprint: 'b'.repeat(64), activation_status: 'enabled' }]
    });
    expect(target.textContent).not.toContain('Unavailable');
    expect(target.textContent).toContain('Active');
  } finally { await unmount(component); }
});

test('searching alternate revisions keeps one formatted card and filters by the draft activation', async (): Promise<void> => {
  const active = candidate('a', true);
  const pending = candidate('b', false);
  pending.contract.description = 'Prepare a quotation';
  pending.contract.input_schema = { type: 'object', properties: { customer: { type: 'string' } }, required: ['customer'] };
  const get = vi.fn<PersonalToolAdministration['get']>().mockResolvedValue(snapshot('one', active, pending));
  const target = document.body;
  const component = mount(PersonalToolCatalog, { target, props: { connectorId: 'dinero', api: { get, update: vi.fn() }, locked: false, accessLost: vi.fn() } });
  try {
    await vi.waitFor(() => expect(target.querySelectorAll('article')).toHaveLength(1));
    const search = target.querySelector<HTMLInputElement>('input[type=search]')!;
    search.value = 'QUOTATION';
    search.dispatchEvent(new Event('input'));
    await tick();
    expect(target.textContent).toContain('Showing 1 of 1 tools');
    target.querySelectorAll<HTMLInputElement>('input[type=checkbox]')[1].click();
    await tick();
    expect(target.textContent).toContain('1 parameter · 1 required');
    expect(target.querySelector('[aria-label="Output schema"]')).not.toBeNull();
    target.querySelector<HTMLButtonElement>('button[role=combobox][value=all]')?.click();
    await tick();
    const disabled = Array.from(target.querySelectorAll<HTMLElement>('[role=option]')).find((option) => option.textContent.trim() === 'Disabled');
    expect(disabled).toBeDefined();
    disabled?.click();
    await tick();
    expect(target.textContent).toContain('No tools match');
    expect(button(target, 'Save tools').disabled).toBe(false);
  } finally { await unmount(component); }
});

test('a full activation batch stays editable and does not lose drafts', async (): Promise<void> => {
  const tools = Array.from({ length: 257 }, (_, index) => {
    const item = candidate('b', false);
    item.fingerprint = index.toString(16).padStart(64, '0');
    item.contract.identity.downstream_name = `tool_${index}`;
    return item;
  });
  const policy = snapshot('one', ...tools);
  const update = vi.fn<PersonalToolAdministration['update']>().mockResolvedValue(policy);
  const state = new PersonalToolState({ get: () => Promise.resolve(policy), update }, 'dinero', vi.fn());
  await state.load();
  for (const item of tools) state.toggle(item.contract.identity.downstream_name, item.fingerprint, 'enabled');
  expect(state.message).toContain('256');
  expect(state.canEdit('tool_256')).toBe(false);
  state.toggle('tool_0', tools[0].fingerprint, 'disabled');
  expect(state.canEdit('tool_256')).toBe(true);
  state.toggle('tool_256', tools[256].fingerprint, 'enabled');
  await state.save();
  const changes = update.mock.calls[0][1].operations;
  expect(changes).toHaveLength(256);
  expect(changes.at(-1)?.capability_key).toBe('tool_256');
});

test('stale deactivation requires fresh review and never replays automatically', async (): Promise<void> => {
  const get = vi.fn<PersonalToolAdministration['get']>().mockResolvedValue(snapshot('one', candidate('a', true)));
  const update = vi.fn<PersonalToolAdministration['update']>().mockRejectedValue(new HttpError(409, 'secret', null));
  const target = document.body;
  const component = mount(PersonalToolCatalog, { target, props: { connectorId: 'dinero', api: { get, update }, locked: false, accessLost: vi.fn() } });
  try {
    await vi.waitFor(() => expect(target.textContent).toContain('Active'));
    const toggle = target.querySelector<HTMLInputElement>('input[type=checkbox]');
    if (!toggle) throw new Error('Missing activation toggle');
    toggle.click();
    await tick();
    button(target, 'Save tools').click();
    await vi.waitFor(() => expect(target.textContent).toContain('Tools changed'));
    expect(update).toHaveBeenCalledWith('dinero', {
      expected_revision: 'one',
      operations: [{ capability_key: 'Draft', fingerprint: 'a'.repeat(64), activation_status: 'disabled' }]
    });
    expect(target.textContent).not.toContain('secret');
    button(target, 'Reload tools').click();
    await vi.waitFor(() => expect(target.textContent).toContain('Active'));
    expect(update).toHaveBeenCalledOnce();
  } finally { await unmount(component); }
});
