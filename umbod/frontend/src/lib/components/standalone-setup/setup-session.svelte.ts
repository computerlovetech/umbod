import { hasSetupTargets } from '#lib/admin/sdk-connectors/domain/sdk-setup.js';
import { ConfigurationDraft, type RuntimeField } from '#lib/components/domains/connectors/sdk/configuration-draft.js';
import type { Action, Pin, Proposal, Request, Response, SetupHost } from './setup-host.js';

type Publication = 'ready' | 'publishing' | 'published' | 'rejected' | 'unknown';
type Phase = 'loading' | 'handoff' | 'edit' | 'saving' | 'unconfirmed' | 'publication' | 'finished' | 'closed';

export class SetupSession {
  readonly #controller = new AbortController();
  #phase = $state<Phase>('loading');
  #proposal = $state.raw<Proposal>();
  #draft = $state.raw(new ConfigurationDraft({}));
  #submitted = $state(false);
  #publication = $state<Publication>('ready');
  #linkFailed = $state(false);

  constructor(readonly request: Request, private readonly host: SetupHost) {}

  get phase(): Phase { return this.#phase; }
  get proposal(): Proposal | undefined { return this.#proposal; }
  get publication(): Publication { return this.#publication; }
  get linkFailed(): boolean { return this.#linkFailed; }
  get fields(): readonly RuntimeField[] { return this.#proposal?.configuration_fields ?? []; }

  value(field: RuntimeField): string | undefined { return this.#draft.value(field); }
  errorFor(field: RuntimeField): string | undefined { return this.#submitted ? this.#draft.errorFor(field) : undefined; }

  change(field: RuntimeField, value: string | undefined): void {
    if (this.#phase === 'edit') this.#draft = this.#draft.change(field, value);
  }

  dispose = (): void => {
    this.#controller.abort();
    this.#draft = new ConfigurationDraft({});
    this.#proposal = undefined;
    this.#phase = 'closed';
  };

  open = async (): Promise<void> => {
    this.#linkFailed = !await this.host.open(this.request.url);
  };

  check = async (): Promise<void> => {
    if (!this.request.sdk) {
      this.#phase = 'handoff';
      return;
    }
    this.#phase = 'loading';
    const result = await this.execute({ action: 'review' });
    if (this.#controller.signal.aborted) return;
    if (result?.status !== 'waiting_for_user') {
      this.accept(result);
      return;
    }
    if (this.#proposal && (!this.matches(result) || this.#proposal.published !== result.published)) {
      this.#phase = 'closed';
      return;
    }
    this.#proposal = result;
    this.#draft = new ConfigurationDraft(result.configuration);
    this.#submitted = false;
    this.#phase = hasSetupTargets(result) ? 'handoff' : 'edit';
  };

  save = async (): Promise<void> => {
    if (this.#phase !== 'edit' || !this.#proposal) return;
    if (Date.parse(this.#proposal.expires_at) <= Date.now()) {
      this.#phase = 'closed';
      return;
    }
    this.#submitted = true;
    const configuration = this.#draft.validate(this.fields);
    if (!configuration) return;
    this.#phase = 'saving';
    const result = await this.execute({ action: 'save', ...this.pin(this.#proposal), configuration });
    if (!this.#controller.signal.aborted) this.accept(result);
  };

  publish = async (): Promise<void> => {
    if (this.#phase !== 'publication' || !this.#proposal || this.#publication !== 'ready') return;
    if (Date.parse(this.#proposal.expires_at) <= Date.now()) {
      this.#phase = 'closed';
      return;
    }
    this.#publication = 'publishing';
    const result = await this.execute({ action: 'publish', ...this.pin(this.#proposal) });
    if (this.#controller.signal.aborted) return;
    if (result?.status === 'published' && this.matches(result)) this.#publication = 'published';
    else this.#publication = result ? 'rejected' : 'unknown';
  };

  finish = (): void => { this.#phase = 'finished'; };

  private accept(result: Response | undefined): void {
    if (result?.status === 'ready') {
      if (!this.#proposal) this.#phase = 'finished';
      else if (!this.matches(result)) this.#phase = 'closed';
      else this.#phase = result.published || this.#proposal.published ? 'finished' : 'publication';
    } else {
      this.#phase = result?.status === 'needs_attention' ? 'closed' : 'unconfirmed';
    }
  }

  private matches(result: { connector_id: string; active_revision_id?: string }): boolean {
    return result.connector_id === this.#proposal?.connector_id && result.active_revision_id === this.#proposal.active_revision_id;
  }

  private pin(proposal: Proposal): Pin {
    return { connector_id: proposal.connector_id, active_revision_id: proposal.active_revision_id };
  }

  private execute(action: Action): Promise<Response | undefined> {
    return this.host.execute(this.request.id, action, this.#controller.signal);
  }
}
