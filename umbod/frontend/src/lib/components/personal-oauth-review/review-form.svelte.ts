import { createPersonalServerSchema, issuerSchema, type PersonalServerCreate } from '#lib/admin/personal-mcp-servers/domain/schemas.js';
import type { PersonalServerDiscovery } from '#lib/admin/personal-mcp-servers/discovery-administration.js';
import { PersonalServerDiscoveryState } from '../admin/personal-mcp-servers/personal-server-discovery-state.svelte.js';
import { PolicyForm } from '../admin/personal-mcp-servers/policy-form.svelte.js';
import { approvalSchema, type Pending, type SaveInput } from './domain/review.js';

type Details = PersonalServerCreate['metadata'] & { endpoint_url: string };

export class ReviewForm {
  #details: Details | undefined;
  #accepted = $state(false);
  #confirmed = $state(false);
  #explicitIssuer = false;
  #explicitKind = false;
  #explicitMethod = false;
  #suggesting = false;
  readonly discovery: PersonalServerDiscoveryState;
  readonly policy = new PolicyForm((field): void => {
    this.invalidate();
    if (field === 'issuer' || field === 'kind') this.policy.set('clientId', '');
    if (field === 'issuer' || field === 'clientId' || field === 'method') this.policy.clearSecret();
    if (this.#suggesting) return;
    if (field === 'issuer') this.#explicitIssuer = true;
    if (field === 'kind') this.#explicitKind = true;
    if (field === 'method') this.#explicitMethod = true;
  });
  readonly summaries: readonly ({ title: string } & Pending['personal_oauth']['prefill'])[];

  constructor(readonly review: Pending, discovery: PersonalServerDiscovery, lostAccess: () => void) {
    const { endpoint_url, personal_oauth } = review;
    this.#details = $state.raw(review.operation === 'create' ? {
      display_name: review.display_name, public_path: review.public_path, capability_description: review.capability_description,
      tool_name_prefix: review.tool_name_prefix, endpoint_url
    } : undefined);
    const saved = review.operation === 'configure' ? review.policy : undefined;
    this.summaries = [
      ...(saved ? [{ title: 'Saved authentication', ...saved }] : []),
      { title: 'Proposed authentication', ...personal_oauth.prefill }
    ];
    this.policy.reset(saved);
    const { client, requested_scopes } = personal_oauth.prefill;
    if (client && (!saved || client.kind !== saved.client.kind)) this.selectKind(client.kind);
    if (client && 'token_endpoint_auth_method' in client && client.token_endpoint_auth_method) {
      this.policy.setMethod(client.token_endpoint_auth_method);
    }
    if (requested_scopes) this.policy.set('scopes', requested_scopes.join(' '));
    if (client && 'approved_issuers' in client) this.policy.set('issuer', client.approved_issuers?.[0] ?? '');
    if (client && 'issuer_url' in client && client.issuer_url) this.policy.set('issuer', client.issuer_url);
    this.discovery = new PersonalServerDiscoveryState(discovery, lostAccess, (client): void => { if (client) this.suggest(); });
    this.discovery.reset(true);
    this.discovery.setEndpoint(endpoint_url);
    if (personal_oauth.metadata.kind !== 'manual_required') this.discovery.acceptPreview(personal_oauth.metadata);
  }

  get details(): Readonly<Details> | undefined { return this.#details; }
  get endpoint(): string { return this.details?.endpoint_url ?? this.review.endpoint_url; }
  get replacement(): boolean { return this.review.operation === 'configure'; }
  get accepted(): boolean { return this.#accepted; }
  get confirmed(): boolean { return this.#confirmed; }
  get unsupportedAutomatic(): boolean {
    return this.policy.automatic && !this.mismatch && this.discovery.result?.automatic_client.kind === 'unavailable';
  }
  get trustsAdvertisedIssuer(): boolean { return this.replacement && this.policy.automatic && !this.policy.issuer; }
  get canAccept(): boolean {
    return !this.unsupportedAutomatic && !this.discovery.pending && (!this.discovery.issuers.length || !!this.discovery.selectedIssuer)
      && (this.trustsAdvertisedIssuer || issuerSchema.safeParse(this.policy.issuer).success);
  }
  get canSave(): boolean { return this.canAccept && this.#confirmed; }
  get mismatch(): boolean { return !!this.discovery.result && this.discovery.result.issuer_url !== this.policy.issuer; }

  private invalidate(): void {
    this.#accepted = false;
    this.#confirmed = false;
  }

  accept = (checked: boolean): void => {
    this.#accepted = checked && this.canAccept;
    this.#confirmed = false;
  };

  confirm = (checked: boolean): void => { this.#confirmed = checked && (this.replacement || this.#accepted); };

  selectKind = (kind: string): void => {
    const previous = this.policy.kind;
    if (previous === kind && this.replacement) return;
    this.policy.setKind(kind);
    if (!this.replacement) return;
    if (previous.startsWith('dynamic_') !== this.policy.automatic) this.policy.set('issuer', '');
    if (!kind.endsWith('_confidential')) this.policy.setMethod('client_secret_basic');
  };

  edit = (name: string, value: string): void => {
    if (!this.details || !Object.hasOwn(this.details, name)) return;
    this.invalidate();
    this.#details = { ...this.details, [name]: value };
    if (name !== 'endpoint_url') return;
    this.discovery.setEndpoint(value);
    this.clearDestination(true);
  };

  private clearDestination(changed: boolean): void {
    this.invalidate();
    this.#suggesting = true;
    if (changed) this.#explicitIssuer = false;
    if (!this.#explicitIssuer) this.policy.set('issuer', '');
    this.policy.set('clientId', '');
    this.policy.clearSecret();
    if (!this.#explicitKind) this.policy.setKind('dynamic_public');
    if (!this.#explicitMethod) this.policy.setMethod('client_secret_basic');
    this.#suggesting = false;
  }

  private suggest(): void {
    const result = this.discovery.result;
    if (!result || this.replacement) return;
    this.#suggesting = true;
    if (!this.#explicitIssuer) this.policy.set('issuer', result.issuer_url);
    const client = result.automatic_client;
    if (client.kind !== 'unavailable' && !this.mismatch) {
      if (!this.#explicitKind) this.policy.setKind(client.kind);
      if (!this.#explicitMethod && this.policy.kind === 'dynamic_confidential' && client.kind === this.policy.kind) {
        this.policy.setMethod(client.token_endpoint_auth_method);
      }
    }
    this.#suggesting = false;
  }

  discover = async (issuer?: string): Promise<void> => {
    if (this.replacement) this.invalidate();
    else this.clearDestination(!!issuer);
    if (issuer) await this.discovery.selectIssuer(issuer);
    else {
      this.discovery.reset(true);
      this.discovery.setEndpoint(this.endpoint);
      await this.discovery.retry();
    }
  };

  input(): SaveInput | undefined {
    if (!this.canSave) return;
    try {
      if (this.review.operation === 'configure') {
        const { review_version, expected_revision, expected_policy_revision } = this.review;
        return approvalSchema.parse({
          review_version, expected_revision, expected_policy_revision, settings: this.policy.settings(), confirm_replacement: true
        });
      }
      if (!this.details) return;
      const { endpoint_url, ...metadata } = this.details;
      return createPersonalServerSchema.parse({
        metadata, configuration: { endpoint_url, oauth_configuration: this.policy.settings() }
      });
    } catch {
      return;
    }
  }

  clear = (): void => {
    this.invalidate();
    this.policy.clearSecret();
  };

  dispose(): void {
    this.discovery.reset(false);
    this.policy.reset();
    this.invalidate();
  }
}
