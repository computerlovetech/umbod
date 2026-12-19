import type { ProposedTarget } from '#lib/admin/portable-connectors/domain/http-setup-fields.js';
import type { SetupDestination } from '#lib/components/domains/connectors/setup/PortableSetupTarget.svelte';
import type { TokenField } from '#lib/portable-http.js';
import type { PortableSetupApprovalField } from '#lib/admin/portable-connectors/domain/portable-setup.js';
import { HttpTargetDraft } from '#lib/components/domains/connectors/portable/http-target-draft.svelte.js';

type TargetField = Extract<PortableSetupApprovalField, ['body', 'http_targets', string, string]>[3];
export type Destination = Pick<ProposedTarget, 'origin' | 'authentication_type'>;

export class TargetDraft extends HttpTargetDraft {
  #invalidSlots = $state.raw<readonly string[]>([]);
  #invalidFields = $state.raw<readonly TargetField[]>([]);

  constructor(readonly proposal: ProposedTarget, destination: Destination, onChange: () => void) {
    super(proposal, destination.origin,
      destination.authentication_type === 'header_token' ? proposal.authentication_type : destination.authentication_type,
      (field, slot) => {
        if (field === 'token') this.#invalidSlots = this.#invalidSlots.filter((name) => name !== slot);
        else this.#invalidFields = this.#invalidFields.filter((name) => name !== field);
        onChange();
      });
  }

  get destinationFields(): SetupDestination {
    return {
      origin: this.origin, originInvalid: this.originInvalid, destination: this.destination,
      allowed: this.allowed, authenticationType: this.authenticationType, authenticationInvalid: this.authenticationInvalid,
      changeOrigin: this.changeOrigin, changeAuthentication: this.changeAuthentication
    };
  }

  get settings(): Destination {
    return { origin: this.origin, authentication_type: this.authenticationType };
  }

  override get originInvalid(): boolean { return this.#invalidFields.includes('origin'); }
  get authenticationInvalid(): boolean { return this.#invalidFields.includes('authentication_type'); }
  override get fields(): TokenField[] {
    return this.credentials.map((field) => this.#invalidSlots.includes(field.slot) ? field : { ...field, error: undefined });
  }

  validate(): void {
    this.#invalidFields = this.destination ? [] : ['origin'];
    this.#invalidSlots = this.credentials.filter(({ error }) => error).map(({ slot }) => slot);
  }

  override clearToken(): void {
    super.clearToken();
    this.#invalidSlots = [];
  }

  reject(fields: readonly PortableSetupApprovalField[]): void {
    const errors = fields.filter((location) => location[1] === 'http_targets' && location[2] === this.proposal.target_id);
    this.#invalidFields = errors.flatMap((location) => location[3] ? [location[3]] : []);
    this.#invalidSlots = this.fields.filter(({ slot, header }) => errors.some((location) =>
      header ? location[3] === 'header_tokens' && (!location[4] || location[4] === slot) : location[3] === 'bearer_token'
    )).map(({ slot }) => slot);
  }
}
