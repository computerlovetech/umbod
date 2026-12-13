import {
  bearerTokenSchema, httpAuthenticationTypeSchema, httpsOriginSchema, type HttpAuthenticationType
} from '#lib/admin/portable-connectors/domain/http-authentication.js';
import type { HttpSetupApproval, HttpSetupApprovalField, ProposedTarget } from '#lib/admin/portable-connectors/domain/http-setup.js';

type TargetField = Extract<HttpSetupApprovalField, ['body', 'http_targets', string, string]>[3];
export type Destination = Pick<ProposedTarget, 'origin' | 'authentication_type'>;

export class TargetDraft {
  origin = $state('');
  authenticationType = $state<HttpAuthenticationType>('none');
  token = $state('');
  #invalidFields = $state.raw<readonly TargetField[]>([]);

  constructor(readonly proposal: ProposedTarget, destination: Destination, private readonly onChange: () => void) {
    this.origin = destination.origin;
    this.authenticationType = destination.authentication_type;
  }

  get settings(): Destination {
    return { origin: this.origin, authentication_type: this.authenticationType };
  }

  get approval(): HttpSetupApproval['http_targets'][string] {
    return this.authenticationType === 'bearer'
      ? { origin: this.origin, authentication_type: 'bearer', bearer_token: this.token }
      : { origin: this.origin, authentication_type: 'none' };
  }

  get destination(): string | undefined { return httpsOriginSchema.safeParse(this.origin).data; }
  get originInvalid(): boolean { return this.#invalidFields.includes('origin'); }
  get authenticationInvalid(): boolean { return this.#invalidFields.includes('authentication_type'); }
  get tokenError(): string | undefined {
    if (!this.#invalidFields.includes('bearer_token')) return undefined;
    return 'Enter a valid bearer token without spaces.';
  }

  changeOrigin = (value: string): void => {
    if (this.origin === value) return;
    this.origin = value;
    this.token = '';
    this.#clearErrors('origin', 'bearer_token');
  };

  changeAuthentication = (value: string): void => {
    if (this.authenticationType === value) return;
    const type = httpAuthenticationTypeSchema.safeParse(value);
    if (!type.success) return;
    this.authenticationType = type.data;
    this.token = '';
    this.#clearErrors('authentication_type', 'bearer_token');
  };

  changeToken = (value: string): void => {
    if (!this.destination || this.authenticationType !== 'bearer') return;
    this.token = value;
    this.#clearErrors('bearer_token');
  };

  validate(): void {
    this.#invalidFields = [
      ...(!this.destination ? ['origin' as const] : []),
      ...(this.authenticationType === 'bearer' && !bearerTokenSchema.safeParse(this.token).success ? ['bearer_token' as const] : [])
    ];
  }

  clearToken(): void {
    this.token = '';
  }

  reject(fields: readonly HttpSetupApprovalField[]): void {
    this.#invalidFields = fields.flatMap((location) =>
      location[1] === 'http_targets' && location[2] === this.proposal.target_id ? [location[3]] : []);
  }

  #clearErrors(...fields: readonly TargetField[]): void {
    this.#invalidFields = this.#invalidFields.filter((field) => !fields.includes(field));
    this.onChange();
  }
}
