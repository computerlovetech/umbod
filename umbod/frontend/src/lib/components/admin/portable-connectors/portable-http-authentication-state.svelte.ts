import { SvelteMap } from 'svelte/reactivity';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import {
  httpTargetInput, httpsOriginSchema, selectableAuthenticationSchema, credentialFields, type TokenField,
  type HttpAuthenticationType, type PortableHttpAuthentication, type PortableHttpAuthenticationUpdate
} from '#lib/admin/portable-connectors/domain/http-authentication.js';
import type { PortableConnectors } from '#lib/admin/portable-connectors/port.js';
import { portableAccessFailure } from './portable-runtime-feedback.js';

type AuthenticationApi = Pick<PortableConnectors, 'getHttpAuthentication' | 'saveHttpAuthentication' | 'removeHttpAuthentication'>;
type Target = PortableHttpAuthentication['targets'][number];
type Draft = Readonly<{ origin: string; authenticationType: HttpAuthenticationType; tokens: Record<string, string>; remove: boolean }>;
type TargetChange =
  | { kind: 'unchanged' | 'invalid' | 'remove' }
  | { kind: 'save'; update: PortableHttpAuthenticationUpdate };
type Notice = Readonly<{ kind: 'success' | 'error' | 'stale'; message: string }>;
type TargetView = Omit<Draft, 'tokens'> & Readonly<{
  id: string;
  description: string;
  storedAuthenticationType: HttpAuthenticationType | undefined;
  originInvalid: boolean;
  fields: readonly TokenField[];
  tokenRequired: boolean;
}>;

function accessMessage(error: unknown): string | undefined {
  switch (portableAccessFailure(error)) {
    case 'expired': return 'Sign in again to manage HTTP authentication.';
    case 'denied': return 'You do not have permission to manage HTTP authentication.';
  }
}

function staleRevision(error: unknown): boolean {
  return error instanceof HttpError && error.status === 409 &&
      typeof error.body === 'object' && error.body !== null && 'detail' in error.body &&
      typeof error.body.detail === 'object' && error.body.detail !== null && 'code' in error.body.detail &&
      error.body.detail.code === 'portable_http_authentication_revision_stale';
}

function initialAuthentication(target: Target): HttpAuthenticationType {
  return Object.keys(target.token_headers).length ? 'header_token' : target.authentication?.authentication_type ?? 'none';
}

function targetView(target: Target, draft: Draft): TargetView {
  const origin = httpsOriginSchema.safeParse(draft.origin);
  const fields = credentialFields(draft.authenticationType, target.token_headers, draft.tokens);
  const entered = fields.some(({ value }) => value);
  const tokenRequired = entered || target.authentication?.authentication_type !== draft.authenticationType || origin.data !== target.authentication?.origin;
  return {
    id: target.target_id, description: target.description,
    origin: draft.origin, authenticationType: draft.authenticationType, remove: draft.remove,
    storedAuthenticationType: target.authentication?.authentication_type,
    originInvalid: !origin.success && Boolean(draft.origin || entered || target.authentication || draft.authenticationType === 'bearer'),
    fields: tokenRequired ? fields : fields.map((field) => ({ ...field, error: undefined })),
    tokenRequired
  };
}

function targetChange(target: Target, draft: Draft, revision: string): TargetChange {
  if (draft.remove) return { kind: 'remove' };
  const origin = httpsOriginSchema.safeParse(draft.origin);
  const stored = target.authentication;
  const fields = credentialFields(draft.authenticationType, target.token_headers, draft.tokens);
  if (!fields.some(({ value }) => value) && draft.authenticationType === initialAuthentication(target) &&
      (origin.data === stored?.origin && (origin.success || draft.origin === ''))) return { kind: 'unchanged' };
  if (!origin.success) return { kind: 'invalid' };
  if (fields.some(({ error }) => error)) return { kind: 'invalid' };
  const input = httpTargetInput(origin.data, draft.authenticationType, fields);
  return { kind: 'save', update: { expected_active_revision_id: revision, ...input } };
}

export class PortableHttpAuthenticationState {
  #authentication = $state.raw<PortableHttpAuthentication>();
  #drafts = new SvelteMap<string, Draft>();
  #request = $state.raw<AbortController>();
  #pending = $state(false);
  #notice = $state.raw<Notice>();
  #reloadAllowed = $state(true);
  #discovered = $state(false);
  #lastRevision: string | undefined;
  #open = false;

  constructor(
    private readonly connectorId: string,
    private readonly api: AuthenticationApi,
    private readonly blocked: () => boolean,
    private readonly onRevisionChanged: () => void
  ) {}

  get loading(): boolean { return !this.#authentication && !this.#notice; }
  get discoveryFailed(): boolean { return !this.#discovered && this.#notice?.kind === 'error'; }
  get pending(): boolean { return this.#pending; }
  get changed(): boolean { return this.#changes().some(({ change }) => change.kind !== 'unchanged'); }
  get valid(): boolean { return this.#changes().every(({ change }) => change.kind !== 'invalid'); }
  get notice(): Notice | undefined { return this.#notice; }
  get reloadAllowed(): boolean { return this.#reloadAllowed; }
  get busy(): boolean { return this.#request !== undefined || this.blocked(); }
  get targets(): readonly TargetView[] {
    return this.#authentication?.targets.map((target) => targetView(target, this.#draft(target))) ?? [];
  }

  open = (): (() => void) => {
    this.#open = true;
    this.#discovered = false;
    this.#reloadAllowed = true;
    void this.load();
    return this.close;
  };

  close = (): void => {
    this.#open = false;
    this.clearDrafts();
    if (!this.#pending) this.#abort();
  };

  clearDrafts = (): void => { this.#drafts.clear(); };

  load = async (): Promise<void> => {
    if (!this.#open || this.#pending || !this.#reloadAllowed) return;
    this.#abort();
    const request = new AbortController();
    this.#request = request;
    this.#authentication = undefined;
    this.#notice = undefined;
    try {
      await this.#read(request);
    } catch (error) {
      if (!request.signal.aborted) this.#unavailable(error, 'Could not load HTTP authentication.');
    } finally {
      if (this.#request === request) this.#request = undefined;
    }
  };

  changeOrigin = (targetId: string, origin: string): void => {
    this.#change(targetId, (draft) => ({ ...draft, origin, tokens: {} }));
  };

  changeAuthenticationType = (targetId: string, value: string): void => {
    if (Object.keys(this.#editableTarget(targetId)?.token_headers ?? {}).length) return;
    const parsed = selectableAuthenticationSchema.safeParse(value);
    if (parsed.success) this.#change(targetId, (draft) => ({ ...draft, authenticationType: parsed.data, tokens: {} }));
  };

  changeToken = (targetId: string, slot: string, value: string): void => {
    this.#change(targetId, (draft) => draft.remove || draft.authenticationType === 'none'
      ? draft : { ...draft, tokens: { ...draft.tokens, [slot]: value } });
  };

  toggleRemoval = (targetId: string): void => {
    if (this.#editableTarget(targetId)?.authentication) {
      this.#change(targetId, (draft) => ({ ...draft, remove: !draft.remove, tokens: {} }));
    }
  };

  save = async (): Promise<boolean> => {
    const revision = this.#authentication?.active_revision_id;
    if (!this.#open || !revision || this.busy || !this.valid) return false;
    const changes = this.#changes().filter(({ change }) => change.kind === 'save' || change.kind === 'remove');
    if (!changes.length) return true;
    return this.#write(revision, changes);
  };

  dispose = (): void => {
    this.close();
    this.#abort();
    this.#pending = false;
  };

  #changes(): readonly { id: string; change: TargetChange }[] {
    const authentication = this.#authentication;
    return authentication?.targets.map((target) => ({
      id: target.target_id, change: targetChange(target, this.#draft(target), authentication.active_revision_id)
    })) ?? [];
  }

  #abort(): void {
    this.#request?.abort();
    this.#request = undefined;
  }

  #editableTarget(targetId: string): Target | undefined {
    return this.busy || !this.#open ? undefined : this.#authentication?.targets.find((target) => target.target_id === targetId);
  }

  #change(targetId: string, apply: (draft: Draft) => Draft): void {
    const target = this.#editableTarget(targetId);
    if (target) {
      this.#drafts.set(targetId, apply(this.#draft(target)));
      if (this.#notice?.kind === 'success') this.#notice = undefined;
    }
  }

  #draft(target: Target): Draft {
    return this.#drafts.get(target.target_id) ?? {
      origin: target.authentication?.origin ?? '',
      authenticationType: initialAuthentication(target),
      tokens: {}, remove: false
    };
  }

  async #read(request: AbortController): Promise<void> {
    const authentication = await this.api.getHttpAuthentication(this.connectorId, request.signal);
    if (request.signal.aborted) return;
    const newRevision = authentication.active_revision_id;
    const revisionChanged = this.#lastRevision !== undefined && newRevision !== this.#lastRevision;
    this.#lastRevision = newRevision;
    if (revisionChanged) {
      this.clearDrafts();
      this.onRevisionChanged();
    }
    this.#authentication = authentication;
    this.#discovered = true;
  }

  async #write(revision: string, changes: readonly { id: string; change: TargetChange }[]): Promise<boolean> {
    const request = new AbortController();
    this.#request = request;
    this.#pending = true;
    this.#notice = undefined;
    for (const [id, draft] of this.#drafts) this.#drafts.set(id, { ...draft, tokens: {} });
    const confirmed: string[] = [];
    try {
      for (const { id, change } of changes) {
        if (request.signal.aborted) return false;
        if (change.kind === 'remove') await this.api.removeHttpAuthentication(this.connectorId, id, revision, request.signal);
        if (change.kind === 'save') await this.api.saveHttpAuthentication(this.connectorId, id, change.update, request.signal);
        if (request.signal.aborted) return false;
        this.#drafts.delete(id);
        confirmed.push(id);
      }
      if (request.signal.aborted) return false;
      await this.#read(request);
      if (request.signal.aborted) return false;
      if (this.#authentication?.active_revision_id !== revision) {
        this.#authentication = undefined;
        this.#notice = { kind: 'stale', message: 'HTTP authentication was saved, but the effective revision changed. Reload to review its settings.' };
        return false;
      }
      this.#notice = { kind: 'success', message: 'HTTP authentication saved.' };
      return true;
    } catch (error) {
      if (!request.signal.aborted) this.#writeFailed(error, confirmed, changes[confirmed.length]?.id);
      return false;
    } finally {
      if (this.#request === request) {
        this.#pending = false;
        this.#request = undefined;
      }
    }
  }

  #writeFailed(error: unknown, confirmed: readonly string[], failedTarget: string | undefined): void {
    const progress = confirmed.length ? `HTTP authentication saved for: ${confirmed.join(', ')}. ` : '';
    if (failedTarget && staleRevision(error)) {
      this.clearDrafts();
      this.#authentication = undefined;
      this.#notice = { kind: 'stale', message: `${progress}The effective revision changed. Reload HTTP authentication before trying again.` };
      return;
    }
    if (!failedTarget) {
      this.#unavailable(error, 'Reload HTTP authentication to see the saved settings.', progress);
      return;
    }
    const rejected = error instanceof HttpError && error.status >= 400 && error.status < 500;
    if (!rejected) this.#drafts.delete(failedTarget);
    const failure = rejected ? 'Could not save' : 'Could not confirm the save of';
    this.#unavailable(error, `${failure} HTTP authentication for ${failedTarget}. Reload to review the settings before trying again.`, progress);
  }

  #unavailable(error: unknown, message: string, progress = ''): void {
    const access = accessMessage(error);
    this.#authentication = undefined;
    if (access) this.clearDrafts();
    this.#reloadAllowed = !access;
    this.#notice = { kind: 'error', message: `${progress}${access ?? message}` };
  }
}
