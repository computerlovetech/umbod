import { SvelteMap } from 'svelte/reactivity';
import type { TargetChanges } from './target-editors.js';
import { HttpTargetDraft } from '#lib/components/domains/connectors/portable/http-target-draft.svelte.js';
import {
  httpTargetInput, type PortableHttpAuthentication
} from '#lib/admin/portable-connectors/domain/http-authentication.js';
import type { PortableConnectorConfiguration } from '#lib/admin/portable-connectors/domain/schemas.js';

type Target = PortableHttpAuthentication['targets'][number];
type Draft = Readonly<{ input: HttpTargetDraft; remove: boolean; replacing: boolean }>;
type TargetView = Draft & Readonly<{
  id: string;
  description: string;
  stored: Target['authentication'];
  unavailable: boolean;
  tokenRequired: boolean;
}>;

function unchanged(target: Target, input: HttpTargetDraft): boolean {
  const stored = target.authentication;
  if (input.fields.some(({ value }) => value)) return false;
  if (input.authenticationType !== (stored?.authentication_type ?? input.allowed[0])) return false;
  if (input.destination !== stored?.origin || (!input.destination && input.origin)) return false;
  if (input.authenticationType !== 'oauth2') return true;
  const previous = stored?.authentication_type === 'oauth2' ? stored : undefined;
  const oauth = input.oauth;
  return !oauth.client_id && !oauth.client_secret && oauth.token_endpoint === (previous?.token_endpoint ?? '') &&
    input.scopeText === (previous?.scopes ?? target.scopes ?? []).join(' ');
}

export class PortableHttpAuthenticationState {
  #authentication = $state.raw<PortableHttpAuthentication>();
  #drafts = new SvelteMap<string, Draft>();
  #saved = $state(false);

  constructor(private readonly blocked: () => boolean) {}

  get activeRevision(): string | undefined { return this.#authentication?.active_revision_id; }
  get visible(): boolean { return Boolean(this.#authentication?.targets.length); }
  get changed(): boolean { return this.#modified().length > 0; }
  get valid(): boolean {
    return !!this.#authentication && this.#modified().every(({ remove, input }) => remove || input.valid);
  }
  get saved(): boolean { return this.#saved; }
  get busy(): boolean { return this.blocked(); }
  get targets(): readonly TargetView[] {
    return this.#authentication?.targets.map((target) => {
      const draft = this.#draft(target);
      return {
        ...draft, id: target.target_id, description: target.description, stored: target.authentication,
        unavailable: !!target.credentials_unavailable,
        tokenRequired: draft.replacing || !target.authentication || !unchanged(target, draft.input)
      };
    }) ?? [];
  }

  accept = (snapshot: PortableConnectorConfiguration, saved: boolean): void => {
    this.close();
    this.#authentication = snapshot.http_authentication;
    for (const target of snapshot.http_authentication.targets) this.#drafts.set(target.target_id, this.#draft(target));
    this.#saved = saved;
  };

  close = (): void => {
    for (const draft of this.#drafts.values()) draft.input.clearToken();
    this.#drafts.clear();
    this.#authentication = undefined;
    this.#saved = false;
  };

  clearSecrets = (): void => {
    for (const { id, input, remove } of this.#modified()) {
      this.#drafts.set(id, { input, remove, replacing: !remove });
    }
    for (const draft of this.#drafts.values()) draft.input.clearToken();
  };

  toggleRemoval = (targetId: string): void => {
    if (this.busy) return;
    const draft = this.#drafts.get(targetId);
    const target = this.#authentication?.targets.find((item) => item.target_id === targetId);
    if (!draft || !(target?.authentication || target?.credentials_unavailable)) return;
    draft.input.clearToken();
    this.#drafts.set(targetId, { ...draft, remove: !draft.remove });
    this.#changed();
  };

  apply = (command: TargetChanges): TargetChanges => {
    const targets = { ...command.http_targets };
    const versions = { ...command.expected_http_versions };
    for (const { id, version, input, remove } of this.#modified()) {
      targets[id] = remove ? null : httpTargetInput(input);
      if (version) versions[id] = version;
    }
    return {
      ...command, http_targets: targets,
      ...(Object.keys(versions).length ? { expected_http_versions: versions } : {})
    };
  };

  #modified(): readonly (Draft & { id: string; version: string | undefined })[] {
    return this.#authentication?.targets.flatMap((target) => {
      const draft = this.#draft(target);
      return draft.remove || draft.replacing || !unchanged(target, draft.input) ? [{ ...draft, id: target.target_id, version: target.version }] : [];
    }) ?? [];
  }

  #changed = (): void => {
    this.#saved = false;
  };

  #draft(target: Target): Draft {
    const draft = this.#drafts.get(target.target_id);
    if (draft) return draft;
    const stored = target.authentication;
    const requirements = { token_headers: target.token_headers, authentication: target.authentication_requirement, scopes: target.scopes };
    const input = new HttpTargetDraft(requirements, stored?.origin ?? '', stored?.authentication_type ?? 'none',
      this.#changed, stored?.authentication_type === 'oauth2' ? stored : undefined);
    return { input, remove: false, replacing: false };
  }
}
