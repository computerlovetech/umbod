import type { ProposedTarget } from '#lib/admin/portable-connectors/domain/http-setup-fields.js';
import { httpTargetInput } from '#lib/admin/portable-connectors/domain/http-authentication.js';
import type { PortableSetupApproval, PortableSetupApprovalField } from '#lib/admin/portable-connectors/domain/portable-setup.js';
import { TargetDraft, type Destination } from './target-draft.svelte.js';
import type { SetupDraft } from './setup-targets.js';

export class HttpSetupDraft implements SetupDraft {
  readonly targets: readonly TargetDraft[];

  constructor(proposals: readonly ProposedTarget[], change: () => void, destinations?: ReadonlyMap<string, Destination>) {
    this.targets = proposals.map((target) => new TargetDraft(target, destinations?.get(target.target_id) ?? target, change));
  }

  get populated(): boolean { return this.targets.length > 0; }

  validate(): string | undefined {
    for (const target of this.targets) target.validate();
    if (this.targets.some((target) => target.authenticationType === 'oauth2' && !target.valid)) {
      return 'Check the OAuth2 endpoint, scopes, client ID and client secret.';
    }
    return this.targets.every((target) => target.valid) ? undefined : '';
  }

  approval(): Pick<PortableSetupApproval, 'http_targets'> {
    return { http_targets: Object.fromEntries(this.targets.map((target) => [target.proposal.target_id, httpTargetInput(target)])) };
  }

  reject(fields: readonly PortableSetupApprovalField[]): void {
    for (const target of this.targets) target.reject(fields);
  }

  clear(): void {
    for (const target of this.targets) target.clearToken();
  }

  retry(): ReturnType<SetupDraft['retry']> {
    const destinations = new Map(this.targets.map((target) => [target.proposal.target_id, target.settings]));
    return (review, change) => new HttpSetupDraft(review.http_targets, change, destinations);
  }
}
