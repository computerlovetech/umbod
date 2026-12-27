import { HttpRevisionDraft } from './http-revision-draft.js';
import { expect, test, vi } from 'vitest';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import {
  appliedRevision, availableRevision, pendingInstallation, revisionDependencies, revisionPair, revisionReceipt, revisionReport, submittedConnector, unconfiguredConnector
} from '#lib/admin/sdk-connectors/fixtures.test-support.js';
import type { SdkConnectors } from '#lib/admin/sdk-connectors/port.js';
import { sdkRow } from '#lib/admin/unified-connectors.js';
import { SdkConnectorWorkspaceState } from './sdk-connector-workspace-state.svelte.js';
import { SdkRevisionState } from './sdk-revision-state.svelte.js';

type RevisionApi = Pick<SdkConnectors, 'getActiveRevision' | 'getRevisionStatus' | 'inspectRevision' | 'applyRevision'>;
const connectorId = submittedConnector.connector_id;
const nextHead = 'cb231e80-4b64-4cb5-9b32-d59dd6281d9b';

function revisionApi(): { [Method in keyof RevisionApi]: ReturnType<typeof vi.fn<RevisionApi[Method]>> } {
  return {
    getActiveRevision: vi.fn<RevisionApi['getActiveRevision']>().mockResolvedValue({ active_revision_id: appliedRevision.active_revision_id }),
    getRevisionStatus: vi.fn<RevisionApi['getRevisionStatus']>().mockResolvedValue(availableRevision),
    inspectRevision: vi.fn<RevisionApi['inspectRevision']>().mockResolvedValue(revisionReport),
    applyRevision: vi.fn<RevisionApi['applyRevision']>().mockResolvedValue(revisionReceipt)
  };
}

const pin = { connector: connectorId, ...revisionPair, review_id: revisionDependencies.review_id };

function fixture(reviewPin?: typeof pin): {
  api: ReturnType<typeof revisionApi>;
  refreshDetails: ReturnType<typeof vi.fn<(signal: AbortSignal) => Promise<boolean>>>;
  state: SdkRevisionState;
} {
  const api = revisionApi();
  const refreshDetails = vi.fn<(signal: AbortSignal) => Promise<boolean>>().mockResolvedValue(true);
  return { api, refreshDetails, state: new SdkRevisionState(connectorId, api, () => false, refreshDetails, reviewPin) };
}

async function prepare(state: SdkRevisionState): Promise<void> {
  await state.reload();
  await state.inspect();
  state.openConfirmation();
  expect(state.confirmation).toEqual(revisionPair);
}

test('applies the exact pending installation only after confirmation with authoring disabled', async (): Promise<void> => {
  const { state, api } = fixture();
  api.getRevisionStatus
    .mockResolvedValueOnce({ ...availableRevision, authoring_enabled: false, installation: pendingInstallation })
    .mockResolvedValue({ ...appliedRevision, authoring_enabled: false, installation: { ...pendingInstallation, delivery_status: 'current' } });
  await prepare(state);
  expect(api.applyRevision).not.toHaveBeenCalled();
  await state.confirm();
  expect(api.applyRevision).toHaveBeenCalledExactlyOnceWith(connectorId, revisionPair, expect.any(AbortSignal));
  expect(state.activeRevisionId).toBe(revisionPair.candidate_revision_id);
  expect(state.canInspect).toBe(false);
});

test.each([
  { candidate_revision_id: nextHead }, { active_revision_id: nextHead },
  { published: false }, { authoring_enabled: false },
  { installation: { ...pendingInstallation, revision_enabled: false } }
])('a stale pinned status %o cannot substitute the live pair on reload', async (change): Promise<void> => {
  const { state, api } = fixture(pin);
  api.getRevisionStatus.mockResolvedValue({ ...availableRevision, ...change });
  await state.initialize();
  await state.reload();
  await state.inspect();
  expect(state.notice?.message).toContain('Inspect the current revision again');
  expect(state.canInspect).toBe(false);
  expect(api.inspectRevision).not.toHaveBeenCalled();
});

test.each([
  { dependencies: undefined }, { dependencies: { ...revisionDependencies, review_id: 'b'.repeat(64) } },
  { active_revision_id: nextHead }, { candidate_revision_id: nextHead }
])('mismatched pinned report %o never exposes target drafts or authorizes a switch', async (change): Promise<void> => {
  const { state, api } = fixture(pin);
  api.inspectRevision.mockResolvedValue({ ...revisionReport, dependencies: revisionDependencies, ...change });
  await state.initialize();
  expect(state.inspection).toBeUndefined();
  expect(state.notice?.message).toContain('Inspect the current revision again');
  state.openConfirmation();
  await state.confirm();
  expect(api.applyRevision).not.toHaveBeenCalled();
});

test('leaving during the initial status read prevents a late pinned review opening', async (): Promise<void> => {
  const { state, api } = fixture(pin);
  const pending = Promise.withResolvers<typeof availableRevision>();
  api.getRevisionStatus.mockReturnValueOnce(pending.promise);
  const opening = state.initialize();
  state.closeReview();
  pending.resolve(availableRevision);
  await opening;
  expect(api.inspectRevision).not.toHaveBeenCalled();
  expect(state.inspection).toBeUndefined();
});

test('a newer draft after review does not retarget an explicit switch or reopen a comparison', async (): Promise<void> => {
  const { state, api } = fixture(pin);
  const targets = revisionDependencies.targets.filter(({ action }) => action === 'retain');
  api.inspectRevision.mockResolvedValue({ ...revisionReport, dependencies: { ...revisionDependencies, targets } });
  await state.initialize();
  expect(api.applyRevision).not.toHaveBeenCalled();
  api.getRevisionStatus.mockResolvedValue({ ...appliedRevision, candidate_revision_id: nextHead });
  state.openConfirmation();
  await state.confirm();
  await state.reload();
  expect(api.applyRevision).toHaveBeenCalledExactlyOnceWith(connectorId, {
    ...revisionPair, review_id: pin.review_id, http_authentication: {}
  }, expect.any(AbortSignal));
  expect(state.canInspect).toBe(false);
  expect(state.inspection).toBeUndefined();
  expect(api.inspectRevision).toHaveBeenCalledOnce();
});

test('a changed head during pinned inspection cannot open a superseded review', async (): Promise<void> => {
  const { state, api } = fixture(pin);
  api.getRevisionStatus.mockResolvedValueOnce(availableRevision).mockResolvedValue({ ...availableRevision, candidate_revision_id: nextHead });
  api.inspectRevision.mockResolvedValue({ ...revisionReport, dependencies: revisionDependencies });
  await state.initialize();
  expect(state.inspection).toBeUndefined();
  expect(state.notice?.message).toContain('Inspect the current revision again');
  expect(state.canInspect).toBe(false);
});

test('cancelling comparison and disposing interrupt observation even when a read ignores abort', async (): Promise<void> => {
  const { api, state } = fixture();
  const pending = Promise.withResolvers<typeof revisionReport>();
  api.inspectRevision.mockReturnValue(pending.promise);
  await state.reload();

  const first = state.inspect();
  expect(state.inspection?.phase).toBe('loading');
  state.closeReview();
  expect(api.inspectRevision.mock.calls[0]?.[2].aborted).toBe(true);
  const second = state.inspect();
  state.dispose();
  expect(api.inspectRevision.mock.calls[1]?.[2].aborted).toBe(true);
  pending.resolve(revisionReport);
  await Promise.all([first, second]);

  expect(state.inspection).toBeUndefined();
  expect(api.applyRevision).not.toHaveBeenCalled();
});

test('superseded status reads cannot restore an obsolete candidate', async (): Promise<void> => {
  const { api, state } = fixture();
  const stale = Promise.withResolvers<typeof availableRevision>();
  api.getRevisionStatus.mockReturnValueOnce(stale.promise).mockResolvedValueOnce(appliedRevision);
  const first = state.reload();
  await state.reload();
  stale.resolve(availableRevision);
  await first;

  expect(api.getRevisionStatus.mock.calls[0]?.[1].aborted).toBe(true);
  expect(state.activeRevisionId).toBe(appliedRevision.active_revision_id);
  expect(state.canInspect).toBe(false);
});

test('requires fresh OAuth2 credentials and all required scopes for revision approval', async (): Promise<void> => {
  const { state, api } = fixture();
  const targets = [{
    target_id: 'tracker', description: 'Records', binding_exists: false, action: 'configure' as const, origin: null, authentication_type: null,
    token_headers: {}, authentication: 'oauth2' as const, scopes: ['read']
  }];
  api.inspectRevision.mockResolvedValue({ ...revisionReport, dependencies: { ...revisionDependencies, targets } });
  await state.reload();
  await state.inspect();
  if (state.inspection?.phase !== 'reviewed') throw new Error('Missing inspection');
  const review = state.inspection.targets[0].review;
  if (!(review instanceof HttpRevisionDraft)) throw new Error('Missing HTTP review');
  const draft = review.drafts.get('tracker');
  if (!draft) throw new Error('Missing configuration');
  draft.changeAuthentication('none');
  expect(draft.authenticationType).toBe('oauth2');
  draft.changeOrigin('https://tracker.example');
  draft.changeOAuth('token_endpoint', 'https://provider.example/token');
  draft.changeOAuth('client_id', 'client');
  draft.changeOAuth('client_secret', 'secret');
  draft.changeOAuth('scopes', 'write');
  expect(state.canConfirm).toBe(false);
  draft.changeOAuth('scopes', 'read write');
  state.openConfirmation();
  await state.confirm();
  expect(api.applyRevision).toHaveBeenCalledExactlyOnceWith(connectorId, {
    ...revisionPair, review_id: revisionDependencies.review_id, http_authentication: {
      tracker: { origin: 'https://tracker.example', authentication_type: 'oauth2', client_id: 'client', client_secret: 'secret',
        token_endpoint: 'https://provider.example/token', scopes: ['read', 'write'] }
    }
  }, expect.any(AbortSignal));
  expect(draft.oauth.client_secret).toBe('');
  expect(draft.oauth.client_id).toBe('');
});

test('retained and removed targets bind apply to the review without resending credentials', async (): Promise<void> => {
  const { state, api } = fixture();
  const targets = revisionDependencies.targets.filter(({ action }) => action !== 'configure');
  api.inspectRevision.mockResolvedValue({ ...revisionReport, dependencies: { ...revisionDependencies, targets } });
  await prepare(state);
  await state.confirm();
  expect(api.applyRevision).toHaveBeenCalledExactlyOnceWith(connectorId, {
    ...revisionPair, review_id: revisionDependencies.review_id, http_authentication: {}
  }, expect.any(AbortSignal));
});

test.each(['close', 'stale', 'denied', 'dispose'])('clears entered credentials on %s and fences old approvals', async (reason): Promise<void> => {
  const { state, api } = fixture();
  const targets = revisionDependencies.targets.filter(({ target_id }) => target_id === 'tracker');
  api.inspectRevision.mockResolvedValue({ ...revisionReport, dependencies: { ...revisionDependencies, targets } });
  await state.reload();
  await state.inspect();
  if (state.inspection?.phase !== 'reviewed') throw new Error('Missing inspection');
  const review = state.inspection.targets[0].review;
  if (!(review instanceof HttpRevisionDraft)) throw new Error('Missing HTTP review');
  const draft = review.drafts.get('tracker');
  if (!draft) throw new Error('Missing configuration');
  draft.changeOrigin('https://tracker.example');
  draft.changeAuthentication('bearer');
  draft.changeToken('bearer_token', 'secret');
  state.openConfirmation();
  expect(state.confirmation).toEqual(revisionPair);
  if (reason === 'dispose') state.dispose();
  if (reason === 'close') {
    state.closeReview();
    await state.inspect();
    expect(state.canConfirm).toBe(false);
  }
  if (reason === 'stale' || reason === 'denied') {
    if (reason === 'stale') api.getRevisionStatus.mockResolvedValue(appliedRevision);
    else api.getRevisionStatus.mockRejectedValue(new HttpError(403, 'Denied', {}));
    await state.reload();
  }
  expect(draft.fields[0].value).toBe('');
  await state.confirm();
  expect(api.applyRevision).not.toHaveBeenCalled();
});

test('a same-pair status refresh retains review, but a different head requires fresh inspection', async (): Promise<void> => {
  const { api, state } = fixture();
  await prepare(state);
  await state.reload();
  expect(state.confirmation).toEqual(revisionPair);

  api.getRevisionStatus.mockResolvedValue({ ...availableRevision, candidate_revision_id: nextHead });
  await state.reload();
  await state.confirm();
  expect(state.confirmation).toBeUndefined();
  expect(state.inspection).toBeUndefined();
  expect(state.canInspect).toBe(true);
  expect(api.applyRevision).not.toHaveBeenCalled();
});

test.each([
  { status: 409, code: 'sdk_active_revision_changed', message: 'Inspect the current revision again' },
  { status: 409, code: 'sdk_drafts_disabled', message: 'Enable it in system settings' },
  { status: 404, code: 'sdk_candidate_not_found', message: 'The requested revision is no longer available' }
])('inspection failure $code clears the pair and reloads status with actionable feedback', async ({ status, code, message }): Promise<void> => {
  const { api, state } = fixture();
  const current = code === 'sdk_drafts_disabled' ? { ...appliedRevision, authoring_enabled: false } : appliedRevision;
  api.getRevisionStatus.mockResolvedValueOnce(availableRevision).mockResolvedValueOnce(current);
  api.inspectRevision.mockRejectedValue(new HttpError(status, 'Unsafe raw error', { detail: { code } }));
  await state.reload();
  await state.inspect();

  expect(state.inspection).toBeUndefined();
  expect(state.activeRevisionId).toBe(appliedRevision.active_revision_id);
  expect(state.notice?.message).toContain(message);
  expect(state.canInspect).toBe(false);
  expect(api.applyRevision).not.toHaveBeenCalled();
});

test('an authorization failure clears privileged revision details and confirmation', async (): Promise<void> => {
  const { api, state } = fixture();
  await prepare(state);
  api.getRevisionStatus.mockRejectedValue(new HttpError(403, 'Denied', {}));
  await state.reload();

  expect(state.availability).toEqual({ phase: 'failed', reason: 'denied' });
  expect(state.activeRevisionId).toBeUndefined();
  expect(state.inspection).toBeUndefined();
  expect(state.confirmation).toBeUndefined();
  expect(state.canInspect).toBe(false);
});

test('confirmed receipt stays acknowledged through refresh failure; a manual reload never replays the write', async (): Promise<void> => {
  const { api, refreshDetails, state } = fixture();
  await prepare(state);
  api.getRevisionStatus.mockResolvedValue(appliedRevision);
  refreshDetails.mockResolvedValueOnce(false);

  await state.confirm();
  expect(state.notice).toEqual({ kind: 'success', message: 'Revision bb231e80 was applied.' });
  expect(state.refreshFailed).toBe(true);
  expect(state.inspection).toBeUndefined();
  expect(state.confirmation).toBeUndefined();
  await state.reload();
  expect(state.refreshFailed).toBe(false);
  expect(api.applyRevision).toHaveBeenCalledExactlyOnceWith(connectorId, revisionPair, expect.any(AbortSignal));
  expect(refreshDetails).toHaveBeenCalledTimes(2);
});

test.each([
  { name: 'wrong connector', receipt: { ...revisionReceipt, connector_id: nextHead } },
  { name: 'wrong previous revision', receipt: { ...revisionReceipt, previous_active_revision_id: nextHead } },
  { name: 'wrong applied revision', receipt: { ...revisionReceipt, active_revision_id: nextHead } }
])('a receipt with $name is not proof of a switch', async ({ receipt }): Promise<void> => {
  const { api, state } = fixture();
  api.applyRevision.mockResolvedValue(receipt);
  await prepare(state);

  await state.confirm();
  expect(state.notice?.message).toContain('Could not confirm');
  expect(state.canInspect).toBe(true);
  state.openConfirmation();
  await state.confirm();
  expect(api.applyRevision).toHaveBeenCalledTimes(1);
});

test('after a lost write response and unavailable status, report the candidate as observed active via the original endpoint', async (): Promise<void> => {
  const { api, state } = fixture();
  api.applyRevision.mockRejectedValue(new HttpError(503, 'Unavailable', { detail: { code: 'sdk_revision_apply_write_unconfirmed' } }));
  await prepare(state);
  api.getRevisionStatus.mockRejectedValue(new HttpError(503, 'Unavailable', {}));

  await state.confirm();
  expect(state.notice?.message).toBe('The follow-up check showed revision bb231e80 was active.');
  expect(state.activeRevisionId).toBe(appliedRevision.active_revision_id);
  expect(state.refreshFailed).toBe(true);
  expect(state.canInspect).toBe(false);
  expect(api.getActiveRevision).toHaveBeenCalledExactlyOnceWith(connectorId, expect.any(AbortSignal));

  api.getRevisionStatus.mockResolvedValue({ ...appliedRevision, active_revision_id: nextHead });
  await state.reload();
  expect(state.activeRevisionId).toBe(nextHead);
  expect(state.notice?.message).toBe('The follow-up check showed revision bb231e80 was active.');
  expect(api.applyRevision).toHaveBeenCalledTimes(1);
});

test.each([
  { code: 'sdk_active_revision_changed', message: 'The active revision or connector state changed' },
  { code: 'sdk_revision_apply_state_changed', message: 'The active revision or connector state changed' },
  { code: 'sdk_candidate_already_active', message: 'That revision was already active' },
  { code: 'sdk_revision_apply_not_eligible', message: 'Check publication and runtime status' },
  { code: 'sdk_drafts_disabled', message: 'Enable it in system settings' },
  { code: 'sdk_revision_apply_ask_policy', message: 'Review the tool invocation policies' },
  { code: 'unrecognized', message: 'Check the connector’s current status' }
])('apply conflict $code gives actionable feedback and requires a new confirmation after refreshing', async ({ code, message }): Promise<void> => {
  const { api, state, refreshDetails } = fixture();
  api.applyRevision.mockRejectedValue(new HttpError(409, 'Conflict', { detail: { code, message: 'Internal error text' } }));
  await prepare(state);
  api.getRevisionStatus.mockResolvedValue({ ...availableRevision, active_revision_id: nextHead });

  await state.confirm();
  expect(state.notice?.kind).toBe('warning');
  expect(state.notice?.message).toContain(message);
  expect(state.notice?.message).not.toContain('Internal error text');
  expect(state.activeRevisionId).toBe(nextHead);
  expect(refreshDetails).toHaveBeenCalledTimes(1);
  expect(state.canInspect).toBe(true);
  await state.confirm();
  expect(api.applyRevision).toHaveBeenCalledTimes(1);
});

test('leaving during apply stops observation without automatic writes or refreshes', async (): Promise<void> => {
  const { api, state, refreshDetails } = fixture();
  const pending = Promise.withResolvers<typeof revisionReceipt>();
  api.applyRevision.mockReturnValue(pending.promise);
  await prepare(state);
  const write = state.confirm();
  state.dispose();
  expect(api.applyRevision.mock.calls[0]?.[2].aborted).toBe(true);
  pending.resolve(revisionReceipt);
  await write;

  expect(state.notice).toBeUndefined();
  expect(refreshDetails).not.toHaveBeenCalled();
  expect(api.applyRevision).toHaveBeenCalledTimes(1);
});

test('workspace interlocks an open publication confirmation and configuration checks with a revision write', async (): Promise<void> => {
  const revision = revisionApi();
  const pendingSwitch = Promise.withResolvers<typeof revisionReceipt>();
  const pendingCheck = Promise.withResolvers<{ valid: true }>();
  const pendingProbe = Promise.withResolvers<{ status: 'success' }>();
  const patch = vi.fn<SdkConnectors['capabilities']['patch']>();
  const runtime = {
    supported: true, published: true, ready: true, diagnostic: 'ready',
    can_publish: false,
    tools: [{ operation_name: 'lookup_record', enabled: false, can_enable: true, invocation_mode: 'direct', policy_revision: 0 }]
  } as const;
  const api: SdkConnectors = {
    ...revision,
    bindingReviews: { prepare: vi.fn(), inspect: vi.fn(), decide: vi.fn() },
    inventory: { get: async () => submittedConnector },
    getRuntime: async () => ({ ...runtime, tools: [...runtime.tools] }),
    publication: { change: vi.fn() },
    capabilities: { get: vi.fn(), patch },
    configuration: {
      get: async () => ({ ...unconfiguredConnector, connection_test: true, configuration: { workspace: 'A', mode: 'preview' } }),
      testConnection: vi.fn().mockReturnValue(pendingProbe.promise),
      validate: vi.fn().mockReturnValue(pendingCheck.promise)
    }
  };
  const selected = sdkRow({ ...submittedConnector, status: 'published', available_actions: ['configure', 'unpublish'] });
  const workspace = new SdkConnectorWorkspaceState({
    connectors: [selected], selected, unifiedRows: [selected], unavailableKinds: []
  }, api, () => 'https://umbod.test/');
  const { revision: state, configuration, runtime: runtimeState } = workspace;
  if (!state || !configuration || !runtimeState) throw new Error('Expected selected connector state');

  revision.applyRevision.mockReturnValue(pendingSwitch.promise);
  await Promise.all([runtimeState.load(), configuration.load(), prepare(state)]);
  runtimeState.toolSettings.toggleActivation('lookup_record');
  workspace.requestPublication(selected, 'Unpublish');
  expect(workspace.pendingPublication?.action).toBe('Unpublish');
  await state.confirm();
  expect(revision.applyRevision).not.toHaveBeenCalled();
  workspace.cancelPublication();
  const probe = configuration.testConnection();
  expect(configuration.probeStatus).toBe('testing');
  workspace.requestPublication(selected, 'Unpublish');
  expect(workspace.pendingPublication).toBeUndefined();
  expect(workspace.canDelete).toBe(false);
  await Promise.all([state.confirm(), runtimeState.saveTools()]);
  expect(revision.applyRevision).not.toHaveBeenCalled();
  expect(patch).not.toHaveBeenCalled();
  pendingProbe.resolve({ status: 'success' });
  await probe;
  const check = configuration.check();
  await state.confirm();
  expect(revision.applyRevision).not.toHaveBeenCalled();
  pendingCheck.resolve({ valid: true });
  await check;

  const applying = state.confirm();
  workspace.requestPublication(selected, 'Unpublish');
  expect(workspace.pendingPublication).toBeUndefined();
  await Promise.all([
    configuration.check(), workspace.configurationWizard?.advance(), runtimeState.saveTools(), runtimeState.changePublication(), state.confirm()
  ]);
  expect(api.configuration.validate).toHaveBeenCalledTimes(1);
  expect(api.bindingReviews.prepare).not.toHaveBeenCalled();
  expect(api.capabilities.patch).not.toHaveBeenCalled();
  expect(api.publication.change).not.toHaveBeenCalled();
  revision.getRevisionStatus.mockResolvedValue(appliedRevision);
  pendingSwitch.resolve(revisionReceipt);
  await applying;
  expect(runtimeState.toolSettings.request.operations).toEqual([{ operation: 'set_capability_activation', capability_kind: 'tool', capability_key: 'lookup_record', activation_status: 'enabled' }]);
  expect(revision.applyRevision).toHaveBeenCalledTimes(1);
  workspace.dispose();
});
