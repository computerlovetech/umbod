import { flushSync, mount, tick, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import type { AgentTokenMetadata, CreateAgentTokenInput, IssuedAgentToken, RotateAgentTokenInput } from '#lib/admin/agent-tokens/domain/schemas.js';
import type { AgentTokens } from '#lib/admin/agent-tokens/port.js';
import AgentTokensWorkspace from './AgentTokensWorkspace.svelte';

vi.mock('#lib/components/feedback/toast-context', () => ({ useToast: () => ({}) }));

const group = { group_id: 'shared-read', label: 'Shared read', description: '', revision: 1 };
const issueTime = Date.parse('2099-05-20T12:30:00Z');
const defaultExpiry = '2099-06-19T12:30:00.000Z';
const createdToken = 'test-issued-secret';
const rotatedToken = 'test-rotated-secret';
const cleanups: Array<() => Promise<void>> = [];

afterEach(async (): Promise<void> => {
  for (const cleanup of cleanups.splice(0)) await cleanup();
  vi.restoreAllMocks();
});

function render(api: AgentTokens, groups: typeof group[] = [group], agents: AgentTokenMetadata[] = []): HTMLElement {
  const target = document.createElement('div');
  document.body.append(target);
  const component = mount(AgentTokensWorkspace, { target, props: { api, agents, groups } });
  cleanups.push(async (): Promise<void> => { await unmount(component); target.remove(); });
  flushSync();
  return target;
}

function button(target: ParentNode, label: string): HTMLButtonElement {
  const match = [...target.querySelectorAll('button')].find((element): boolean =>
    (element.getAttribute('aria-label') ?? element.textContent?.trim()) === label
  );
  if (!match) throw new Error(`Missing button: ${label}`);
  return match;
}

function field(target: ParentNode, name: string): HTMLInputElement {
  const input = target.querySelector<HTMLInputElement>(`[name="${name}"]`);
  if (!input) throw new Error(`Missing field: ${name}`);
  return input;
}

function picker(target: ParentNode, label: string): HTMLButtonElement {
  const named = [...target.querySelectorAll('label')].find((item) => item.textContent?.trim() === label);
  const trigger = named && [...target.querySelectorAll<HTMLButtonElement>('[role="combobox"]')].find((item) => item.id === named.htmlFor);
  if (!trigger) throw new Error(`Missing picker: ${label}`);
  return trigger;
}

async function choose(target: ParentNode, label: string, value: string): Promise<void> {
  picker(target, label).click();
  await tick();
  const option = [...target.querySelectorAll<HTMLElement>('[role="option"]')].find((item) => item.textContent?.trim() === value);
  if (!option) throw new Error(`Missing option: ${value}`);
  option.click();
  await tick();
}

function setupApi(initialAgents: AgentTokenMetadata[] = []): { api: AgentTokens } & {
  [Operation in 'create' | 'rotate' | 'revoke' | 'deleteRevoked']: ReturnType<typeof vi.fn<AgentTokens[Operation]>>;
} {
  let agents = initialAgents;
  const create = vi.fn(async (input: CreateAgentTokenInput): Promise<IssuedAgentToken> => {
    const metadata: AgentTokenMetadata = { ...input, agent_id: 'a'.repeat(32), credential_id: 'b'.repeat(32), status: 'active' };
    agents = [metadata];
    return { metadata, token: createdToken };
  });
  const rotate = vi.fn(async (agentId: string, input: RotateAgentTokenInput): Promise<IssuedAgentToken> => {
    const previous = agents.find((agent) => agent.agent_id === agentId);
    if (!previous) throw new Error('Agent not found');
    const metadata: AgentTokenMetadata = { ...previous, ...input, credential_id: 'c'.repeat(32), status: 'active' };
    agents = [metadata];
    return { metadata, token: rotatedToken };
  });
  const revoke = vi.fn(async (agentId: string): Promise<void> => {
    agents = agents.map((agent): AgentTokenMetadata => agent.agent_id === agentId ? { ...agent, status: 'revoked' } : agent);
  });
  const deleteRevoked = vi.fn(async (agentId: string, credentialId: string): Promise<void> => {
    agents = agents.filter((agent) => agent.agent_id !== agentId || agent.credential_id !== credentialId);
  });
  const api: AgentTokens = { list: async (): Promise<AgentTokenMetadata[]> => agents, create, rotate, revoke, deleteRevoked };
  return { api, create, rotate, revoke, deleteRevoked };
}

it('issues with the default expiration, rotates to Never, and confirms revocation without retaining secrets', async (): Promise<void> => {
  vi.spyOn(Date, 'now').mockReturnValue(issueTime);
  const { api, create, rotate, revoke } = setupApi();
  const target = render(api);
  const list = target.querySelector('[aria-label="Agent tokens"]');
  expect(list?.textContent).toContain('No agent tokens yet.');
  button(target, 'Create agent token').click();
  await tick();
  field(target, 'display_name').value = 'Research worker';
  await choose(target, 'Group', 'Shared read (shared-read)');
  expect(picker(target, 'Expiration').textContent).toContain('30 days');
  button(target, 'Create token').click();
  await vi.waitFor(() => expect(target.querySelector('dialog')?.textContent).toContain(createdToken));
  expect(create).toHaveBeenCalledWith({ display_name: 'Research worker', group_id: group.group_id, expires_at: defaultExpiry });
  expect(list?.textContent).toContain('Group: Shared read');
  expect(list?.textContent).not.toContain(createdToken);
  button(target, 'Done').click();
  await tick();
  expect(target.textContent).not.toContain(createdToken);

  button(target, 'Rotate token for Research worker').click();
  await tick();
  expect(target.querySelectorAll('[role="combobox"]')).toHaveLength(1);
  await choose(target, 'Expiration', 'Never');
  button(target, 'Rotate token').click();
  await vi.waitFor(() => expect(target.querySelector('dialog')?.textContent).toContain(rotatedToken));
  expect(rotate).toHaveBeenCalledWith('a'.repeat(32), { expires_at: null });
  expect(list?.textContent).toContain('Never expires');
  button(target, 'Done').click();
  await tick();
  expect(target.textContent).not.toContain(rotatedToken);

  button(target, 'Revoke token for Research worker').click();
  await tick();
  expect(target.querySelector('dialog')?.textContent).toContain('a'.repeat(32));
  expect(revoke).not.toHaveBeenCalled();
  button(target, 'Revoke token').click();
  await vi.waitFor(() => expect(list?.textContent).toContain('revoked'));
  expect(revoke).toHaveBeenCalledWith('a'.repeat(32));
  expect(target.querySelector('dialog')).toBeNull();
});

const revokedAgent: AgentTokenMetadata = {
  agent_id: 'a'.repeat(32),
  credential_id: 'b'.repeat(32),
  display_name: 'Research worker',
  group_id: group.group_id,
  expires_at: null,
  status: 'revoked'
};

it('offers deletion instead of rotation on revoked rows and removes only the confirmed credential', async (): Promise<void> => {
  const activeAgent: AgentTokenMetadata = { ...revokedAgent, agent_id: 'c'.repeat(32), credential_id: 'd'.repeat(32), display_name: 'Active worker', status: 'active' };
  const agents = [revokedAgent, activeAgent];
  const { api, deleteRevoked } = setupApi(agents);
  const target = render(api, [group], agents);

  expect(target.querySelector('[aria-label="Rotate token for Research worker"]')).toBeNull();
  expect(target.querySelector('[aria-label="Delete token for Active worker"]')).toBeNull();
  button(target, 'Delete token for Research worker').click();
  await tick();
  expect(deleteRevoked).not.toHaveBeenCalled();
  button(target, 'Delete token').click();
  await vi.waitFor(() => expect(target.textContent).not.toContain('Research worker'));

  expect(deleteRevoked).toHaveBeenCalledExactlyOnceWith(revokedAgent.agent_id, revokedAgent.credential_id);
  expect(target.textContent).toContain('Active worker');
  expect(target.querySelector('dialog')).toBeNull();
});

it('keeps a revoked row and reports an error when deletion fails', async (): Promise<void> => {
  const agents = [revokedAgent];
  const { api, deleteRevoked } = setupApi(agents);
  deleteRevoked.mockRejectedValueOnce(new Error('Deletion failed'));
  const target = render(api, [group], agents);

  button(target, 'Delete token for Research worker').click();
  await tick();
  button(target, 'Delete token').click();

  await vi.waitFor(() => expect(target.querySelector('[role="alert"]')?.textContent).toContain('could not be confirmed'));
  expect(target.textContent).toContain('Research worker');
});

it('requires a group even when creating an agent token that never expires', async (): Promise<void> => {
  const { api, create } = setupApi();
  const missingGroups = render(api, []);
  expect(button(missingGroups, 'Create agent token').disabled).toBe(true);
  expect(missingGroups.querySelector('a')?.getAttribute('href')).toBe('/admin/access');
  const target = render(api);
  button(target, 'Create agent token').click();
  await tick();
  field(target, 'display_name').value = 'Research worker';
  await choose(target, 'Expiration', 'Never');
  button(target, 'Create token').click();
  await tick();
  expect(target.querySelector('[role="alert"]')?.textContent).toContain('select a group');
  expect(create).not.toHaveBeenCalled();
  await choose(target, 'Group', 'Shared read (shared-read)');
  button(target, 'Create token').click();
  await vi.waitFor(() => expect(create).toHaveBeenCalledWith({ display_name: 'Research worker', group_id: group.group_id, expires_at: null }));
});

it('marks a token expired while the inventory remains open', async (): Promise<void> => {
  vi.useFakeTimers();
  try {
    vi.setSystemTime(new Date('2099-01-01T12:00:00Z'));
    const { api } = setupApi();
    const { metadata } = await api.create({ display_name: 'Research worker', group_id: group.group_id, expires_at: '2099-01-01T12:00:10Z' });
    const target = render(api, [group], [metadata]);
    expect(target.textContent).toContain('active');
    vi.advanceTimersByTime(15_000);
    await tick();
    expect(target.textContent).toContain('expired');
  } finally {
    vi.useRealTimers();
  }
});
