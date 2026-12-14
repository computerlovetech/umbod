import {
  httpTargetInput, selectableAuthenticationSchema, httpsOriginSchema, credentialFields, type TokenField, type HttpAuthenticationType
} from '#lib/admin/portable-connectors/domain/http-authentication.js';
import type { HttpSetupApproval, HttpSetupApprovalField, ProposedTarget } from '#lib/admin/portable-connectors/domain/http-setup.js';

type TargetField = Extract<HttpSetupApprovalField, ['body', 'http_targets', string, string]>[3];
export type Destination = Pick<ProposedTarget, 'origin' | 'authentication_type'>;

export class TargetDraft {
  origin = $state('');
  authenticationType = $state<HttpAuthenticationType>('none');
  #tokens = $state.raw<Record<string, string>>({});
  #invalidSlots = $state.raw<readonly string[]>([]);
  #invalidFields = $state.raw<readonly TargetField[]>([]);

  constructor(readonly proposal: ProposedTarget, destination: Destination, private readonly onChange: () => void) {
    this.origin = destination.origin;
    this.authenticationType = Object.keys(proposal.token_headers).length || destination.authentication_type === 'header_token'
      ? proposal.authentication_type : destination.authentication_type;
  }

  get settings(): Destination {
    return { origin: this.origin, authentication_type: this.authenticationType };
  }

  get approval(): HttpSetupApproval['http_targets'][string] {
    return httpTargetInput(this.origin, this.authenticationType, this.fields);
  }

  get destination(): string | undefined { return httpsOriginSchema.safeParse(this.origin).data; }
  get originInvalid(): boolean { return this.#invalidFields.includes('origin'); }
  get authenticationInvalid(): boolean { return this.#invalidFields.includes('authentication_type'); }
  get fields(): TokenField[] {
    return credentialFields(this.authenticationType, this.proposal.token_headers, this.#tokens)
      .map((field) => this.#invalidSlots.includes(field.slot) ? field : { ...field, error: undefined });
  }

  changeOrigin = (value: string): void => {
    if (this.origin === value) return;
    this.origin = value;
    this.clearToken();
    this.#clearErrors('origin');
  };

  changeAuthentication = (value: string): void => {
    if (Object.keys(this.proposal.token_headers).length || this.authenticationType === value) return;
    const type = selectableAuthenticationSchema.safeParse(value);
    if (!type.success) return;
    this.authenticationType = type.data;
    this.clearToken();
    this.#clearErrors('authentication_type');
  };

  changeToken = (slot: string, value: string): void => {
    if (!this.destination || this.authenticationType === 'none') return;
    this.#tokens = { ...this.#tokens, [slot]: value };
    this.#invalidSlots = this.#invalidSlots.filter((name) => name !== slot);
    this.onChange();
  };

  validate(): void {
    this.#invalidFields = this.destination ? [] : ['origin'];
    this.#invalidSlots = credentialFields(this.authenticationType, this.proposal.token_headers, this.#tokens)
      .filter(({ error }) => error).map(({ slot }) => slot);
  }

  clearToken(): void {
    this.#tokens = {};
    this.#invalidSlots = [];
  }

  reject(fields: readonly HttpSetupApprovalField[]): void {
    const errors = fields.filter((location) => location[2] === this.proposal.target_id);
    this.#invalidFields = errors.flatMap((location) => location[3] ? [location[3]] : []);
    this.#invalidSlots = this.fields.filter(({ slot, header }) => errors.some((location) =>
      header ? location[3] === 'header_tokens' && (!location[4] || location[4] === slot) : location[3] === 'bearer_token'
    )).map(({ slot }) => slot);
  }

  #clearErrors(...fields: readonly TargetField[]): void {
    this.#invalidFields = this.#invalidFields.filter((field) => !fields.includes(field));
    this.onChange();
  }
}
