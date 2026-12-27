import { stubDecisionLocks } from '#lib/components/standalone-setup/decision-locks.test-support.js';
import { afterEach, expect, test, vi } from 'vitest';
import { completed, groupReview, namespaceReview, pending, reference, sourceReview } from '#lib/components/deletion-review/review.test-support.js';
import type { SetupHost } from '#lib/components/standalone-setup/setup-host.js';
import { HostView } from './host-view.js';

const id = reference.interactionId;
const deletion = {
  status: 'waiting_for_user', mechanism: 'embedded_review', interaction_id: id,
  expires_at: '2099-12-01T10:00:00Z', resource_uri: 'ui://umbod/connector-setup/index.html'
};

const personal = {
  status: 'waiting_for_user', mechanism: 'embedded_review', setup_id: id,
  expires_at: deletion.expires_at, resource_uri: deletion.resource_uri,
  personal_oauth: {
    impact: 'new_connector', prefill: { requested_scopes: ['untrusted-hint'] },
    metadata: { kind: 'manual_required', reason: 'missing_endpoint' }
  }
};

const replacement = {
  ...personal,
  personal_oauth: {
    ...personal.personal_oauth, impact: 'replacement_unpublishes_and_requires_reauthorization',
    metadata: { kind: 'manual_required', reason: 'not_requested' }
  }
};

function result(payload: unknown, operation = 'delete_connector'): { structuredContent: unknown } {
  return { structuredContent: { result: { operation, result: payload } } };
}

let view: HostView;
afterEach((): void => {
  view.clear();
  localStorage.clear();
  vi.unstubAllGlobals();
});

function start(pin: string): {
  execute: ReturnType<typeof vi.fn<SetupHost['execute']>>;
  open: ReturnType<typeof vi.fn<SetupHost['open']>>;
  send: ReturnType<typeof vi.fn<typeof fetch>>;
} {
  const execute = vi.fn<SetupHost['execute']>().mockResolvedValue(undefined);
  stubDecisionLocks();
  const send = vi.fn<typeof fetch>().mockResolvedValue(Response.json({ ...pending(), mechanism: 'embedded_review' }));
  vi.stubGlobal('fetch', send);
  vi.stubGlobal('origin', location.origin);
  const open = vi.fn<SetupHost['open']>().mockResolvedValue(true);
  view = new HostView(document.body, { execute, open }, pin);
  return { execute, send, open };
}

test('replacing an SDK handoff disposes its session and loads only the authoritative embedded review', async (): Promise<void> => {
  const { execute, send } = start(location.origin);
  view.show(result({
    status: 'waiting_for_user', setup_id: id, expires_at: deletion.expires_at,
    review_url: `https://workspace.example/setup/${id}`
  }, 'update_connector_configuration'));
  expect(execute).toHaveBeenCalledWith(id, { action: 'review' }, expect.any(AbortSignal));
  const signal = execute.mock.calls[0][2];
  expect(signal.aborted).toBe(false);
  expect(send).not.toHaveBeenCalled();
  view.show(result(deletion));
  expect(signal.aborted).toBe(true);
  await vi.waitFor(() => expect(document.body.textContent).toContain('calendar'));
  expect(send).toHaveBeenCalledExactlyOnceWith(
    `/api/admin/connector-deletion-reviews/${id}`, expect.objectContaining({ method: 'GET' })
  );
  expect(execute).toHaveBeenCalledTimes(1);
  view.show(result(deletion, 'unrelated'));
  expect(document.body.childElementCount).toBe(0);
});

test('does not open a malformed setup handoff', (): void => {
  const { execute, send, open } = start('');
  view.show(result({
    status: 'waiting_for_user', setup_id: id, expires_at: deletion.expires_at, review_url: `https://workspace.example/setup/unknown/${id}`
  }, 'update_connector_configuration'));
  expect(document.querySelector('button')).toBeNull();
  expect(open).not.toHaveBeenCalled();
  expect(execute).not.toHaveBeenCalled();
  expect(send).not.toHaveBeenCalled();
});

test.each([
  ['update_connector_configuration', 'mcp'],
  ['prepare_connector_setup', 'mcp']
])('%s opens %s setup only as a link without a trusted pin', (operation, kind): void => {
  const { execute, send, open } = start('');
  const url = `https://Workspace.Example:443/setup/${kind}/${id}`;
  view.show(result({
    status: 'waiting_for_user', setup_id: id, expires_at: deletion.expires_at, review_url: url
  }, operation));
  const link = document.querySelector('button');
  if (!link) throw new Error('Missing setup link');
  link.click();
  expect(open).toHaveBeenCalledExactlyOnceWith(url);
  expect(execute).not.toHaveBeenCalled();
  expect(send).not.toHaveBeenCalled();
});

test('group handoffs reject connector responses and load only the matching embedded group', async (): Promise<void> => {
  const { send, execute } = start(location.origin);
  view.show(result(deletion, 'delete_group'));
  await vi.waitFor(() => expect(document.body.textContent).toContain('Review unavailable'));
  expect(document.body.textContent).not.toContain('calendar');
  send.mockResolvedValueOnce(Response.json({ ...groupReview('team', '<img src=x>', 7), mechanism: 'embedded_review' }));
  view.show(result(deletion, 'delete_group'));
  await vi.waitFor(() => expect(document.body.textContent).toContain('Permanently delete group'));
  expect(document.body.textContent).toContain('<img src=x>');
  expect(document.querySelector('img')).toBeNull();
  expect(send).toHaveBeenLastCalledWith(`/api/admin/action-reviews/${id}`, expect.objectContaining({ method: 'GET' }));
  expect(execute).not.toHaveBeenCalled();
});

test.each([
  { initial: namespaceReview(crypto.randomUUID(), 'Research', 3, 5), change: { root_revision: 6 }, label: 'namespace' },
  { initial: sourceReview(crypto.randomUUID(), 'Research'), change: { pending: 'none' }, label: 'skill source' }
])('$label handoffs reject a different operation and pin the target across remounts', async ({ initial, change, label }): Promise<void> => {
  const { send, execute } = start(location.origin);
  const review = { ...initial, mechanism: 'embedded_review' };
  const handoff = result(deletion, initial.operation);
  send.mockResolvedValueOnce(Response.json({ ...groupReview('team', 'Wrong', 3), mechanism: 'embedded_review' }));
  view.show(handoff);
  await vi.waitFor(() => expect(document.body.textContent).toContain('Review unavailable'));
  send.mockResolvedValueOnce(Response.json(review));
  view.show(handoff);
  await vi.waitFor(() => expect(document.body.textContent).toContain(`Permanently delete ${label}`));
  send.mockResolvedValueOnce(Response.json({ ...review, target: { ...review.target, ...change } }));
  view.show(handoff);
  await vi.waitFor(() => expect(document.body.textContent).toContain('Review unavailable'));
  expect(document.body.textContent).not.toContain('Research');
  expect(execute).not.toHaveBeenCalled();
});

test('only the mapping update handoff opens a reset and renders quoted pairs as data', async (): Promise<void> => {
  const { send } = start(location.origin);
  const pair = { external_value: ' <img src=x>\n', group_id: ' TEAM ' };
  const review = {
    ...pending(), mechanism: 'embedded_review', operation: 'reset_provider_group_mappings', receipt: null,
    target: { source: 'admin_override', revision: 'a'.repeat(64), mappings: [pair] }
  };
  view.show(result(deletion, review.operation));
  expect(send).not.toHaveBeenCalled();
  send.mockResolvedValueOnce(Response.json(review));
  view.show(result(deletion, 'update_provider_group_mappings'));
  await vi.waitFor(() => expect(document.body.textContent).toContain('Reset mappings'));
  for (const value of Object.values(pair)) expect(document.body.textContent).toContain(JSON.stringify(value));
  expect(document.querySelector('img')).toBeNull();
});

test('only an update interaction can open the pinned HTTP binding review', async (): Promise<void> => {
  const { send, execute } = start(location.origin);
  const operation = 'update_connector_configuration';
  const review = {
    ...pending(), mechanism: 'embedded_review', operation: 'delete_sdk_target_binding', receipt: null,
    consequences: ['Remove the saved destination and credentials from Umbod.'],
    target: {
      connector: { connector_kind: 'sdk', connector_id: `sdk:${crypto.randomUUID()}` },
      target: { kind: 'http', target_id: 'reports' }, active_revision_id: crypto.randomUUID(), binding_version: crypto.randomUUID()
    }
  };
  view.show(result(deletion, review.operation));
  view.show(result(deletion, 'save_sdk_bindings'));
  view.show(result({ ...deletion, setup_id: id }, operation));
  expect(send).not.toHaveBeenCalled();
  const handoff = result(deletion, operation);
  view.show(handoff);
  await vi.waitFor(() => expect(document.body.textContent).toContain('Review unavailable'));
  send.mockResolvedValueOnce(Response.json(review));
  view.show(handoff);
  await vi.waitFor(() => expect(document.body.textContent).toContain('Permanently delete HTTP binding'));
  const { connector, target, active_revision_id, binding_version } = review.target;
  for (const value of [connector.connector_id, target.kind, target.target_id, active_revision_id, binding_version, ...review.consequences]) {
    expect(document.body.textContent).toContain(value);
  }
  send.mockResolvedValueOnce(Response.json({ ...review, target: { ...review.target, binding_version: crypto.randomUUID() } }));
  view.show(handoff);
  await vi.waitFor(() => expect(document.body.textContent).toContain('Review unavailable'));
  expect(send).toHaveBeenLastCalledWith(`/api/admin/action-reviews/${id}`, expect.objectContaining({ method: 'GET' }));
  expect(execute).not.toHaveBeenCalled();
});

test('personal preparation and recovery use the private proposal route, never the setup bridge', async (): Promise<void> => {
  const { send, execute } = start(location.origin);
  send.mockImplementation((): Promise<Response> => Promise.resolve(Response.json({
    status: 'registered', setup_id: id, mechanism: 'embedded_review', connector_id: 'calendar', authorization_mode: 'personal'
  })));
  for (const [payload, operation] of [
    [personal, 'prepare_connector_setup'], [replacement, 'update_connector_configuration'],
    [personal, 'recover_setup'], [replacement, 'recover_setup']
  ] as const) {
    view.show(result(payload, operation));
    await vi.waitFor(() => expect(document.body.textContent).toContain('calendar'));
    expect(document.body.textContent).not.toContain('untrusted-hint');
  }
  const read = [`/api/admin/connector-proposals/${id}`, expect.objectContaining({ method: 'GET' })];
  expect(send.mock.calls).toEqual([read, read, read, read]);
  expect(execute).not.toHaveBeenCalled();
});

test('non-actionable personal references cannot load a review or fall through to SDK setup', (): void => {
  const { send, execute } = start(location.origin);
  const link = { status: personal.status, setup_id: id, review_url: `https://workspace.example/setup/${id}` };
  view.show(result({ ...link, mechanism: 'browser_review' }, 'update_connector_configuration'));
  view.show(result(link, 'recover_setup'));
  view.show(result(personal, 'read_setup'));
  view.show(result(personal, 'update_connector_configuration'));
  view.show(result(replacement, 'prepare_connector_setup'));
  view.show(result({ ...personal, expires_at: '2000-01-01T00:00:00Z' }, 'recover_setup'));
  view.show(result({ ...personal, review_url: `https://workspace.example/setup/${id}` }, 'prepare_connector_setup'));
  view.show(result({
    status: personal.status, mechanism: personal.mechanism, setup_id: id, expires_at: personal.expires_at, delivery: 'pending'
  }, 'recover_setup'));
  expect(send).not.toHaveBeenCalled();
  expect(execute).not.toHaveBeenCalled();
});

test.each(['https://foreign.example', '__UMBOD_ADMIN_REVIEW_ORIGIN__'])('rejects a mismatched pin: %s', (pin): void => {
  const { send } = start(pin);
  view.show(result(deletion));
  view.show(result(personal, 'prepare_connector_setup'));
  expect(send).not.toHaveBeenCalled();
  expect(document.querySelector('button')).toBeNull();
});

test('rejects an opaque sandbox even with a matching document URL', (): void => {
  const { send } = start(location.origin);
  vi.stubGlobal('origin', 'null');
  view.show(result(deletion));
  view.show(result(personal, 'recover_setup'));
  expect(send).not.toHaveBeenCalled();
});

test.each([
  { mechanism: 'browser_review' }, { interaction_id: '../other' }, { status: 'completed' },
  { expires_at: '2099-12-01T10:00:00+05:00' }, { expires_at: 'tomorrow' },
  { resource_uri: 'ui://other' }, { decision: 'approve' }
])('does not open a malformed or non-embedded handoff: %j', (change): void => {
  const { send, execute } = start(location.origin);
  view.show(result({ ...deletion, ...change }));
  expect(send).not.toHaveBeenCalled();
  expect(execute).not.toHaveBeenCalled();
  expect(document.body.childElementCount).toBe(0);
});

test('redelivery after an ambiguous decision and pending reconciliation remains read-only across unrelated results', async (): Promise<void> => {
  const { send } = start(location.origin);
  send.mockImplementation((_, options): Promise<Response> => {
    if (options?.method === 'POST') return Promise.reject(new Error('Lost response'));
    return Promise.resolve(Response.json({ ...pending(), mechanism: 'embedded_review' }));
  });
  view.show(result(deletion));
  const approve = await vi.waitFor((): HTMLButtonElement => {
    const button = [...document.querySelectorAll('button')].find((item) => item.textContent.trim() === 'Permanently delete connector');
    if (!button) throw new Error('Missing approval button');
    return button;
  });
  approve.click();
  await vi.waitFor(() => expect(document.querySelector('button')?.textContent).toMatch(/check status/i));
  const other = 'a0cb9a25-f916-4976-a09c-b19449d1709c';
  send.mockResolvedValueOnce(Response.json({ ...pending(), mechanism: 'embedded_review', interaction_id: other }));
  view.show(result({ ...deletion, interaction_id: other }));
  await vi.waitFor(() => expect(document.body.textContent).toContain('Permanently delete connector'));
  view.clear();
  view = new HostView(document.body, { execute: vi.fn(), open: vi.fn() }, location.origin);
  view.show(result(deletion));
  await vi.waitFor(() => expect(document.body.textContent).toContain('calendar'));
  const buttons = [...document.querySelectorAll('button')];
  expect(buttons).toHaveLength(1);
  expect(buttons[0].textContent).toMatch(/check status/i);
  send.mockResolvedValueOnce(Response.json({ ...completed(), mechanism: 'embedded_review' }));
  buttons[0].click();
  await vi.waitFor(() => expect(document.querySelector('[role=status]')?.textContent).toMatch(/deleted/i));
  expect(send.mock.calls.filter(([, options]) => options?.method !== 'GET')).toMatchObject([
    [`/api/admin/connector-deletion-reviews/${id}/decision`, { method: 'POST', body: JSON.stringify({ decision: 'approve' }) }]
  ]);
});

test('a failed tool result clears the prior review without reloading it', (): void => {
  const { send } = start(location.origin);
  view.show(result(deletion));
  expect(document.body.childElementCount).toBeGreaterThan(0);
  view.show({ ...result(deletion), isError: true });
  expect(send).toHaveBeenCalledTimes(1);
  expect(document.body.childElementCount).toBe(0);
});
