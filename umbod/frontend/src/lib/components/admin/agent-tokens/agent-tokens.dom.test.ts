import { flushSync, mount, tick, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import type { AgentTokenMetadata, CreateAgentTokenInput, IssuedAgentToken, RotateAgentTokenInput } from '#lib/admin/agent-tokens/domain/schemas.js';
import type { AgentTokens } from '#lib/admin/agent-tokens/port.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { AgentTokensState } from './agent-tokens-state.svelte.js';
import AgentTokensWorkspace from './AgentTokensWorkspace.svelte';

type NavigationGuard = (event: { cancel: () => void; type: 'link'; shallow: false }) => void;
const navigation = vi.hoisted(() => ({ beforeNavigate: vi.fn<(guard: NavigationGuard) => void>() }));
vi.mock('$app/navigation', () => navigation);
vi.mock('#lib/components/feedback/toast-context', () => ({ useToast: () => ({}) }));

const pair = { group_id: 'shared-read', instance_id: 'a'.repeat(32) };
const group = { ...pair, label: 'Shared read', description: 'Reports', revision: 1 };
const issueTime = Date.parse('2099-05-20T12:30:00Z');
const defaultExpiry = '2099-06-19T12:30:00.000Z';
const createdToken = 'test-issued-secret';
const rotatedToken = 'test-rotated-secret';
const cleanups: Array<() => Promise<void>> = [];

afterEach(async (): Promise<void> => {
  for (const cleanup of cleanups.splice(0)) await cleanup();
  navigation.beforeNavigate.mockClear();
  vi.unstubAllGlobals();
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
  [Operation in 'create' | 'update' | 'rotate' | 'revoke' | 'deleteRevoked']: ReturnType<typeof vi.fn<AgentTokens[Operation]>>;
} {
  let agents = initialAgents;
  const create = vi.fn((input: CreateAgentTokenInput): Promise<IssuedAgentToken> => {
    const metadata: AgentTokenMetadata = { ...input, revision: 1, stale_memberships: [], agent_id: 'a'.repeat(32), credential_id: 'b'.repeat(32), status: 'active' };
    agents = [metadata];
    return Promise.resolve({ metadata, token: createdToken });
  });
  const update = vi.fn<AgentTokens['update']>((agentId, input): Promise<AgentTokenMetadata> => {
    const previous = agents.find((agent) => agent.agent_id === agentId);
    if (!previous) return Promise.reject(new Error('Agent not found'));
    const metadata = { ...previous, display_name: input.display_name, memberships: input.memberships, stale_memberships: [], revision: previous.revision + 1 };
    agents = [metadata];
    return Promise.resolve(metadata);
  });
  const rotate = vi.fn((agentId: string, input: RotateAgentTokenInput): Promise<IssuedAgentToken> => {
    const previous = agents.find((agent) => agent.agent_id === agentId);
    if (!previous) return Promise.reject(new Error('Agent not found'));
    const metadata: AgentTokenMetadata = { ...previous, ...input, credential_id: 'c'.repeat(32), status: 'active' };
    agents = [metadata];
    return Promise.resolve({ metadata, token: rotatedToken });
  });
  const revoke = vi.fn((agentId: string): Promise<void> => {
    agents = agents.map((agent): AgentTokenMetadata => agent.agent_id === agentId ? { ...agent, status: 'revoked' } : agent);
    return Promise.resolve();
  });
  const deleteRevoked = vi.fn((agentId: string, credentialId: string): Promise<void> => {
    agents = agents.filter((agent) => agent.agent_id !== agentId || agent.credential_id !== credentialId);
    return Promise.resolve();
  });
  const api: AgentTokens = {
    list: (): Promise<AgentTokenMetadata[]> => Promise.resolve(agents), create, update, rotate, revoke, deleteRevoked
  };
  return { api, create, update, rotate, revoke, deleteRevoked };
}

it('issues with the default expiration, rotates to Never, and confirms revocation without retaining secrets', async (): Promise<void> => {
  vi.spyOn(Date, 'now').mockReturnValue(issueTime);
  const { api, create, rotate, revoke } = setupApi();
  const target = render(api);
  const list = target.querySelector('[aria-label="Agents"]');
  expect(list?.textContent).toContain('No agents yet.');
  button(target, 'Create agent').click();
  await tick();
  field(target, 'display_name').value = 'Research worker';
  checkbox(target, 'Shared read').click();
  expect(picker(target, 'Token expiration').textContent).toContain('30 days');
  button(dialog(target), 'Create agent').click();
  await vi.waitFor(() => expect(target.querySelector('dialog')?.textContent).toContain(createdToken));
  expect(create).toHaveBeenCalledWith({ display_name: 'Research worker', memberships: [pair], expires_at: defaultExpiry });
  expect(list?.textContent).toContain('Shared read');
  expect(list?.textContent).not.toContain(createdToken);
  button(target, 'Done').click();
  await tick();
  expect(target.textContent).not.toContain(createdToken);

  button(target, 'Rotate token for Research worker').click();
  await tick();
  expect(target.querySelectorAll('[role="combobox"]')).toHaveLength(1);
  await choose(target, 'Token expiration', 'Never');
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
  memberships: [pair],
  revision: 3,
  stale_memberships: [],
  expires_at: null,
  status: 'revoked'
};

it('offers deletion and rotation on revoked rows and removes only the confirmed credential', async (): Promise<void> => {
  const activeAgent: AgentTokenMetadata = { ...revokedAgent, agent_id: 'c'.repeat(32), credential_id: 'd'.repeat(32), display_name: 'Active worker', status: 'active' };
  const agents = [revokedAgent, activeAgent];
  const { api, deleteRevoked } = setupApi(agents);
  const target = render(api, [group], agents);

  expect(button(target, 'Rotate token for Research worker').disabled).toBe(false);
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

function dialog(target: ParentNode): HTMLDialogElement {
  const match = target.querySelector('dialog');
  if (!match) throw new Error('Missing agent dialog');
  return match;
}

function checkbox(target: ParentNode, label: string): HTMLInputElement {
  const match = [...target.querySelectorAll('label')].find((item) => item.textContent?.includes(label))?.querySelector('input');
  if (!match) throw new Error(`Missing checkbox: ${label}`);
  return match;
}

it('creates an agent without a group and links the exact identity to Permissions', async (): Promise<void> => {
  const { api, create } = setupApi();
  const target = render(api, []);
  button(target, 'Create agent').click();
  await tick();
  field(target, 'display_name').value = ' Research worker ';
  await choose(target, 'Token expiration', 'Never');
  button(dialog(target), 'Create agent').click();
  await vi.waitFor(() => expect(target.textContent).toContain(createdToken));
  expect(create).toHaveBeenCalledWith({ display_name: 'Research worker', memberships: [], expires_at: null });
  expect(target.textContent).toContain('No groups');
  expect(target.querySelector('a')?.getAttribute('href')).toBe(`/admin/access/permissions/connectors?agent=${'a'.repeat(32)}`);
});

it('edits name and multiple memberships without offering expiry or disclosing a token', async (): Promise<void> => {
  const { api, update, rotate } = setupApi([revokedAgent]);
  const second = { group_id: 'other', instance_id: 'b'.repeat(32) };
  const target = render(api, [group, { ...second, label: 'Other', description: '', revision: 1 }], [revokedAgent]);
  button(target, 'Edit').click();
  await tick();
  expect(field(target, 'display_name').value).toBe(revokedAgent.display_name);
  expect(target.querySelector('[role="combobox"]')).toBeNull();
  field(target, 'display_name').value = ' Build ';
  checkbox(target, 'Other').click();
  button(target, 'Save changes').click();
  await vi.waitFor(() => expect(target.querySelector('dialog')).toBeNull());
  expect(update).toHaveBeenCalledWith(revokedAgent.agent_id, { display_name: 'Build', memberships: [pair, second], expected_revision: 3 });
  expect(target.textContent).toContain('Shared read, Other');
  expect(rotate).not.toHaveBeenCalled();
  expect(target.textContent).not.toContain(createdToken);
});

it('blocks rotation and requires explicit removal without selecting a same-ID replacement', async (): Promise<void> => {
  const stale = { ...pair, instance_id: 'deleted' };
  const agents = [{ ...revokedAgent, memberships: [stale], stale_memberships: [stale], status: 'active' as const }];
  const { api, update } = setupApi(agents);
  const target = render(api, [group], agents);
  expect(target.textContent).toContain('shared-read (deleted)');
  expect(target.querySelector('[aria-label^="Rotate token"]')).toBeNull();
  expect(button(target, 'Revoke token for Research worker').disabled).toBe(false);
  button(target, 'Edit').click();
  await tick();
  expect(checkbox(target, 'Shared read').checked).toBe(false);
  expect(button(target, 'Save changes').disabled).toBe(true);
  checkbox(target, 'Remove shared-read').click();
  await tick();
  button(target, 'Save changes').click();
  await vi.waitFor(() => expect(target.textContent).toContain('No groups'));
  expect(update).toHaveBeenCalledWith(revokedAgent.agent_id, expect.objectContaining({ memberships: [] }));
  expect(button(target, 'Rotate token for Research worker').disabled).toBe(false);
});

it('reports conflicts without retrying an edit or displaying the error body', async (): Promise<void> => {
  const { api, update } = setupApi([revokedAgent]);
  update.mockRejectedValueOnce(new HttpError(409, 'Conflict', createdToken));
  const target = render(api, [group], [revokedAgent]);
  button(target, 'Edit').click();
  await tick();
  button(target, 'Save changes').click();
  await vi.waitFor(() => expect(target.querySelector('[role="alert"]')?.textContent).toContain('Reload'));
  expect(update).toHaveBeenCalledTimes(1);
  expect(target.textContent).not.toContain(createdToken);
});

it('guards navigation with an unsaved membership draft until it is discarded', async (): Promise<void> => {
  const { api } = setupApi([revokedAgent]);
  const target = render(api, [group], [revokedAgent]);
  const [guard] = navigation.beforeNavigate.mock.calls[0];
  const cancel = vi.fn<() => void>();
  const confirm = vi.fn<Window['confirm']>().mockReturnValue(false);
  vi.stubGlobal('confirm', confirm);
  button(target, 'Edit').click();
  await tick();
  checkbox(target, 'Shared read').click();
  guard({ cancel, type: 'link', shallow: false });
  expect(confirm).toHaveBeenCalledOnce();
  expect(cancel).toHaveBeenCalledOnce();
  button(target, 'Cancel').click();
  await tick();
  guard({ cancel, type: 'link', shallow: false });
  expect(confirm).toHaveBeenCalledOnce();
  expect(cancel).toHaveBeenCalledOnce();
});

it('discards late issuance after the workspace account changes', async (): Promise<void> => {
  const { api } = setupApi();
  const state = new AgentTokensState(api, [], []);
  state.openCreate();
  const fields = new FormData();
  fields.set('display_name', 'Worker');
  const pending = state.save(fields);
  state.dispose();
  await pending;
  expect(state.dialog).toEqual({ kind: 'closed' });
  expect(state.agents).toEqual([]);
});

it('marks a token expired while the inventory remains open', async (): Promise<void> => {
  vi.useFakeTimers();
  try {
    vi.setSystemTime(new Date('2099-01-01T12:00:00Z'));
    const { api } = setupApi();
    const { metadata } = await api.create({ display_name: 'Research worker', memberships: [pair], expires_at: '2099-01-01T12:00:10Z' });
    const target = render(api, [group], [metadata]);
    expect(target.textContent).toContain('active');
    vi.advanceTimersByTime(15_000);
    await tick();
    expect(target.textContent).toContain('expired');
  } finally {
    vi.useRealTimers();
  }
});
