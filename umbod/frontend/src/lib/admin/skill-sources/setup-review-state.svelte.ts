import { z } from 'zod';
import { AuthenticationRequiredError, HttpError, SchemaValidationError } from '../infrastructure/transport.js';
import type { SetupStatus } from './domain/setup-schemas.js';
import { skillSourceDefinitionSchema } from './domain/schemas.js';
import type { SkillSourceSetups } from './setup-port.js';
import { interpretSkillSourceError } from './skill-source-state-errors.js';
import { sourceStrategies, type SkillSourceDraft, type SkillSourceIssues } from './skill-source-state-model.js';

const alreadySaved = z.object({ detail: z.object({ code: z.literal('already_saved') }) });

type Pending = Extract<SetupStatus, { status: 'waiting_for_user' }>;
type Review = Exclude<SetupStatus, Pending>
  | { status: 'loading' | 'missing' | 'signin' | 'forbidden' | 'unavailable' | 'already_saved' }
  | (Pending & { draft: SkillSourceDraft });
type Operation = 'status' | 'save' | 'cancel';

export class SetupReviewState {
  #review = $state.raw<Review>({ status: 'loading' });
  #operation = $state<Operation>();
  #uncertain = $state(false);
  #error = $state('');
  #issues = $state.raw<SkillSourceIssues>();
  #controller = new AbortController();
  #expiry?: ReturnType<typeof setTimeout>;

  constructor(private readonly id: string, private readonly api: SkillSourceSetups) {}

  get review(): Review { return this.#review; }
  get operation(): Operation | undefined { return this.#operation; }
  get uncertain(): boolean { return this.#uncertain; }
  get error(): string { return this.#error; }
  get issues(): SkillSourceIssues | undefined { return this.#issues; }
  get locked(): boolean { return Boolean(this.#operation) || this.#uncertain; }

  change = (draft: SkillSourceDraft): void => {
    if (this.#review.status !== 'waiting_for_user' || this.locked) return;
    this.#review = { ...this.#review, draft };
    this.#issues = undefined;
    this.#error = '';
  };

  load = (): Promise<void> => this.#run('status', (signal) => this.api.status(this.id, signal));

  save = async (): Promise<void> => {
    const review = this.#review;
    if (review.status !== 'waiting_for_user' || this.locked || this.#expired()) return;
    const strategy = sourceStrategies.forType(review.proposal.source.type);
    const parsed = skillSourceDefinitionSchema.safeParse(strategy.definitionFrom(review.draft));
    if (!parsed.success) {
      const failure = interpretSkillSourceError(new SchemaValidationError('outbound', parsed.error.issues));
      if (failure.kind === 'invalid') this.#issues = failure;
      return;
    }
    await this.#run('save', (signal) => this.api.approve(this.id, { source: parsed.data }, signal));
  };

  cancel = async (): Promise<void> => {
    if (this.#review.status !== 'waiting_for_user' || this.locked || this.#expired()) return;
    await this.#run('cancel', (signal) => this.api.cancel(this.id, signal));
  };

  dispose = (): void => {
    this.#controller.abort();
    clearTimeout(this.#expiry);
  };

  #expired = (): boolean => {
    if (this.#review.status !== 'waiting_for_user' || this.locked) return false;
    if (Date.parse(this.#review.expires_at) > Date.now()) return false;
    this.#review = { setup_id: this.id, status: 'expired' };
    return true;
  };

  async #run(operation: Operation, send: (signal: AbortSignal) => Promise<SetupStatus>): Promise<void> {
    const { signal } = this.#controller;
    if (signal.aborted || this.#operation) return;
    this.#operation = operation;
    this.#error = '';
    let result: SetupStatus;
    try {
      result = await send(signal);
    } catch (error) {
      if (!signal.aborted) this.#failure(error, operation);
      this.#operation = undefined;
      if (!signal.aborted) this.#expired();
      return;
    }
    this.#operation = undefined;
    if (signal.aborted) return;
    this.#accept(result);
    this.#expired();
  }

  #accept(result: SetupStatus): void {
    clearTimeout(this.#expiry);
    this.#uncertain = false;
    if (result.status !== 'waiting_for_user') {
      this.#review = result;
      return;
    }
    const source = result.proposal.source;
    const draft = this.#review.status === 'waiting_for_user'
      ? this.#review.draft : sourceStrategies.forType(source.type).draftFrom(source);
    this.#review = { ...result, draft };
    this.#expiry = setTimeout(this.#expired, Date.parse(result.expires_at) - Date.now());
  }

  #failure(error: unknown, operation: Operation): void {
    const status = error instanceof HttpError ? error.status : undefined;
    if (error instanceof AuthenticationRequiredError || status === 401) this.#review = { status: 'signin' };
    else if (status === 403) this.#review = { status: 'forbidden' };
    else if (status === 404 || (error instanceof SchemaValidationError && error.direction === 'outbound')) this.#review = { status: 'missing' };
    else if (error instanceof HttpError && status === 409 && alreadySaved.safeParse(error.body).success) {
      this.#review = { status: 'already_saved' };
    }
    else if (status === 409) this.#review = { status: 'changed', setup_id: this.id };
    else if (status === 422 && operation === 'save') this.#error = 'Configuration not saved. Check the source settings and access.';
    else if (this.#review.status === 'waiting_for_user') this.#uncertain = true;
    else this.#review = { status: 'unavailable' };
  }
}
