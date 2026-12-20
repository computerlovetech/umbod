import type { SkillSource, SkillSourceListItem, SkillSourceType } from './domain/schemas.js';
import type { SkillSourceDescriptor } from './domain/source-types.js';
import type { SkillSources } from './port.js';
import type { InterpretSkillSourceSyncError, SyncAccessLoss } from './skill-source-sync-errors.js';
import { SkillSourceSyncState } from './skill-source-sync-state.svelte.js';
import type { SkillSourceSync } from './sync-port.js';
import {
  sourceStrategies, wizardSourceType, type SourceConnection,
  type EditableSkillSourceField, type InterpretSkillSourceError, type RepositoryCheckFailure,
  type SkillSourceAccess, type SkillSourceDraft, type SkillSourceFailure, type SkillSourceIssues
} from './skill-source-state-model.js';

export type SkillSourceRow = Readonly<{
  id: string;
  revision: number;
  draft: SkillSourceDraft;
  type: SkillSourceType;
}>;

export type InventoryRow = SkillSourceRow | Readonly<Extract<SkillSourceListItem, { type: 'unsupported' }>>;

type Inventory =
  | { readonly kind: 'loading' | 'failed' }
  | { readonly kind: 'ready'; readonly items: readonly InventoryRow[]; readonly providers: readonly SkillSourceDescriptor[] };

type ConfigurationCheck = { readonly kind: 'unchecked' | 'checked' | 'unavailable' } | SkillSourceIssues;
type Target = { readonly kind: 'create'; readonly type: SkillSourceType; readonly check: ConfigurationCheck }
  | ({ readonly kind: 'edit' } & SkillSourceRow);
type Feedback =
  | { readonly kind: 'none' | 'saved' | 'missing' | 'conflict' }
  | { readonly kind: 'uncertain'; readonly checked?: SkillSourceRow }
  | (RepositoryCheckFailure & { readonly operation: 'check' | 'save' })
  | SkillSourceIssues;

type Form = Readonly<{
  kind: 'form';
  setup: boolean;
  target: Target;
  draft: SkillSourceDraft;
  feedback: Feedback;
  reloadFailed: boolean;
  verifyList: boolean;
}>;

type Screen =
  | { readonly kind: 'list' }
  | { readonly kind: 'source' }
  | { readonly kind: 'connection'; readonly form: Form }
  | { readonly kind: 'opening' | 'read-failed' | 'missing'; readonly id: string }
  | { readonly kind: 'delete'; readonly target: SkillSourceRow; readonly uncertain: boolean }
  | { readonly kind: 'sync'; readonly source: SkillSourceRow }
  | { readonly kind: 'setup'; readonly step: 'review' | 'publish' | 'published'; readonly source: SkillSourceRow }
  | Form;

type Pending = 'list' | 'detail' | 'validate' | 'save' | 'delete';

function rowFrom(source: SkillSource): SkillSourceRow {
  return {
    id: source.id, type: source.type, revision: source.configuration_version, draft: sourceStrategies.forType(source.type).draftFrom(source)
  };
}

function editorFrom(row: SkillSourceRow, feedback: Feedback, setup: boolean): Form {
  return {
    kind: 'form', setup, target: { kind: 'edit', ...row },
    draft: row.draft, feedback, reloadFailed: false, verifyList: false
  };
}

export class SkillSourcesState {
  readonly #sync: SkillSourceSyncState;
  readonly sync: Pick<SkillSourceSyncState, 'view' | 'checkStatus' | 'preparePreview' | 'preview'>;
  #inventory = $state.raw<Inventory>({ kind: 'loading' });
  #screen = $state.raw<Screen>({ kind: 'list' });
  #pending = $state<Pending | null>(null);
  #access = $state<'signin' | 'forbidden' | null>(null);
  #notice = $state('');
  #disposed = false;
  #validation: AbortController | undefined;
  #setupDrafts: Partial<Record<SkillSourceType, Partial<Record<SkillSourceAccess, SkillSourceDraft>>>> = {};

  constructor(
    private readonly api: SkillSources,
    private readonly interpret: InterpretSkillSourceError,
    syncApi: SkillSourceSync,
    interpretSync: InterpretSkillSourceSyncError
  ) {
    const sync = new SkillSourceSyncState(syncApi, interpretSync, this.#loseAccess);
    this.#sync = sync;
    this.sync = {
      get view(): SkillSourceSyncState['view'] { return sync.view; },
      checkStatus: sync.checkStatus, preparePreview: sync.preparePreview, preview: sync.preview
    };
  }

  get inventory(): Inventory { return this.#inventory; }
  get screen(): Screen { return this.#screen; }
  get access(): 'signin' | 'forbidden' | null { return this.#access; }
  get notice(): string { return this.#notice; }
  get pending(): Pending | 'publish' | null { return this.sync.view.pending === 'publish' ? 'publish' : this.#pending; }
  #capabilities(type: SkillSourceType): ReturnType<typeof sourceStrategies.capabilities> {
    return sourceStrategies.capabilities(type, this.#inventory.kind === 'ready' ? this.#inventory.providers : []);
  }

  get #currentType(): SkillSourceType {
    const screen = this.#screen;
    switch (screen.kind) {
      case 'connection': return screen.form.target.type;
      case 'form':
      case 'delete': return screen.target.type;
      case 'sync':
      case 'setup': return screen.source.type;
      default: return wizardSourceType;
    }
  }

  get canCreate(): boolean { return this.#capabilities(this.#currentType).canCreate; }
  get canEdit(): boolean { return this.#capabilities(this.#currentType).canEdit; }
  get canSync(): boolean { return this.#capabilities(this.#currentType).canSync; }
  get canDelete(): boolean { return this.#capabilities(this.#currentType).canDelete; }
  get canDismiss(): boolean { return this.pending === null || this.pending === 'validate'; }
  get canGoBackInSetup(): boolean {
    const screen = this.#screen;
    return this.canDismiss && (screen.kind === 'connection' || (screen.kind === 'form'
      && screen.setup && screen.target.kind === 'create' && screen.feedback.kind !== 'uncertain'));
  }
  get issues(): SkillSourceIssues | undefined {
    const form = this.#screen;
    if (form.kind !== 'form') return undefined;
    if (form.target.kind === 'create' && form.target.check.kind === 'invalid') return form.target.check;
    return form.feedback.kind === 'invalid' ? form.feedback : undefined;
  }
  get canCheck(): boolean {
    const form = this.#screen;
    return this.canCreate && form.kind === 'form' && form.target.kind === 'create'
      && form.feedback.kind !== 'uncertain' && this.pending === null;
  }
  get canSave(): boolean {
    const form = this.#screen;
    if (form.kind !== 'form' || this.pending || ['conflict', 'missing'].includes(form.feedback.kind)) return false;
    if (form.target.kind === 'create' ? !this.canCreate || form.target.check.kind !== 'checked' : !this.canEdit) return false;
    if (form.feedback.kind !== 'uncertain') return true;
    return form.target.kind === 'edit' && form.feedback.checked?.revision === form.target.revision;
  }
  get canReload(): boolean {
    return this.#screen.kind === 'form' && this.#screen.target.kind === 'edit'
      && ['conflict', 'uncertain'].includes(this.#screen.feedback.kind);
  }

  refreshList = async (): Promise<void> => {
    if (this.#blocked()) return;
    if (this.#screen.kind !== 'list' && !this.#startVerification()) return;
    const confirmed = this.#inventory.kind === 'ready' ? this.#inventory.providers : undefined;
    this.#inventory = { kind: 'loading' };
    await this.#run('list', async (): Promise<Inventory> => {
      const providers = confirmed ?? await this.api.listTypes();
      if (this.#disposed) return { kind: 'loading' };
      return { kind: 'ready', providers, items: (await this.api.list()).map((item) => item.type === 'unsupported' ? item : rowFrom(item)) };
    }, (inventory) => { this.#inventory = inventory; }, () => { this.#inventory = { kind: 'failed' }; });
  };

  create = (): void => {
    if (this.#blocked() || this.#screen.kind !== 'list' || !this.canCreate) return;
    this.#setupDrafts = {};
    this.#screen = { kind: 'source' };
  };

  chooseSource = (access: SkillSourceAccess): void => {
    if (this.#blocked() || this.#screen.kind !== 'source' || !this.canCreate) return;
    const strategy = sourceStrategies.forType(wizardSourceType);
    const form: Form = {
      kind: 'form', setup: true, target: { kind: 'create', type: wizardSourceType, check: { kind: 'unchecked' } },
      draft: this.#setupDrafts[wizardSourceType]?.[access] ?? strategy.newDraft(access),
      feedback: { kind: 'none' }, reloadFailed: false, verifyList: false
    };
    this.#screen = strategy.needsConnection(form.draft) ? { kind: 'connection', form } : form;
  };

  #rememberDraft(type: SkillSourceType, draft: SkillSourceDraft): void {
    const drafts = this.#setupDrafts[type] ??= {};
    drafts[draft.access] = draft;
  }

  backSetup = (): void => {
    if (!this.canGoBackInSetup) return;
    this.#cancelValidation();
    const screen = this.#screen;
    if (screen.kind === 'connection') {
      const { draft, target } = screen.form;
      this.#rememberDraft(target.type, sourceStrategies.forType(target.type).withoutConnection(draft));
      this.#screen = { kind: 'source' };
    } else if (screen.kind === 'form') {
      if (sourceStrategies.forType(screen.target.type).needsConnection(screen.draft)) this.#screen = { kind: 'connection', form: screen };
      else {
        this.#rememberDraft(screen.target.type, screen.draft);
        this.#screen = { kind: 'source' };
      }
    }
  };

  saveAndPreview = async (): Promise<void> => {
    const form = this.#screen;
    if (this.#blocked() || form.kind !== 'form' || !form.setup) return;
    if (form.target.kind === 'create' && !this.canSave) await this.validate();
    if (this.#screen.kind === 'form' && this.#screen.draft === form.draft) await this.save();
  };

  configureSetup = async (): Promise<void> => {
    const setup = this.#screen;
    if (this.#blocked() || !this.canEdit || setup.kind !== 'setup' || setup.step !== 'review') return;
    const reload = this.sync.view.configurationChanged;
    const form = editorFrom(setup.source, { kind: reload ? 'conflict' : 'none' }, true);
    this.#setScreen(form);
    if (reload) await this.#readSource(setup.source.id, form);
  };

  reviewSetup = (): void => {
    const setup = this.#screen;
    if (!this.#blocked() && setup.kind === 'setup' && setup.step === 'publish') {
      this.#screen = { ...setup, step: 'review' };
    }
  };

  confirmSetup = (): void => {
    const setup = this.#screen;
    if (!this.#blocked() && setup.kind === 'setup' && setup.step === 'review' && this.sync.view.canPublish) {
      this.#screen = { ...setup, step: 'publish' };
    }
  };

  publishSetup = async (): Promise<void> => {
    const setup = this.#screen;
    if (this.#blocked() || setup.kind !== 'setup' || setup.step !== 'publish' || !this.sync.view.canPublish) return;
    const confirmed = await (this.#sync.view.removesAll ? this.#sync.publishRemoval() : this.#sync.publish());
    if (this.#screen === setup) this.#screen = { ...setup, step: confirmed ? 'published' : 'review' };
  };

  open = async (id: string): Promise<void> => {
    if (this.#blocked() || this.#screen.kind !== 'list' || this.#inventory.kind !== 'ready') return;
    const source = this.#inventory.items.find((item) => item.id === id);
    if (source && source.type !== 'unsupported' && this.#capabilities(source.type).canEdit) await this.#readSource(id);
  };

  openSync = (id: string): void => {
    if (this.#blocked() || this.#screen.kind !== 'list' || this.#inventory.kind !== 'ready') return;
    const source = this.#inventory.items.find((item) => item.id === id);
    if (!source || source.type === 'unsupported' || !this.#capabilities(source.type).canSync) return;
    this.#notice = '';
    this.#setScreen({ kind: 'sync', source });
  };

  publishSync = async (mode: 'standard' | 'remove-all'): Promise<boolean> => {
    const screen = this.#screen;
    if (screen.kind !== 'sync' || this.#blocked() || this.sync.view.unchanged) return false;
    const confirmed = await (mode === 'remove-all' ? this.#sync.publishRemoval() : this.#sync.publish());
    if (!confirmed || this.#screen !== screen) return false;
    this.#notice = `Published snapshot for ${screen.source.draft.name}.`;
    this.#setScreen({ kind: 'list' });
    return true;
  };

  requestDelete = (id: string): void => {
    if (this.#blocked() || this.#screen.kind !== 'list' || this.#inventory.kind !== 'ready') return;
    const target = this.#inventory.items.find((item) => item.id === id);
    if (!target || target.type === 'unsupported' || !this.#capabilities(target.type).canDelete) return;
    this.#notice = '';
    this.#setScreen({ kind: 'delete', target, uncertain: false });
  };

  cancelDelete = (): void => {
    if (!this.#blocked() && this.#screen.kind === 'delete') this.#setScreen({ kind: 'list' });
  };

  verifyDeletion = async (): Promise<void> => {
    if (this.#blocked() || this.#screen.kind !== 'delete' || !this.#screen.uncertain) return;
    this.cancelDelete();
    await this.refreshList();
  };

  confirmDelete = async (): Promise<void> => {
    const screen = this.#screen;
    if (this.#blocked() || !this.canDelete || screen.kind !== 'delete' || screen.uncertain) return;
    const { id, revision, draft: { name } } = screen.target;
    let changed = false;
    await this.#run('delete', () => this.api.delete(id, { expected_configuration_version: revision }),
      () => { this.#removeSource(id, `Deleted ${name}.`); },
      (failure) => {
        switch (failure.kind) {
          case 'missing': this.#removeSource(id, `${name} no longer exists.`); break;
          case 'conflict':
            this.#notice = `${name} changed. Review the current source before deleting it.`;
            this.#setScreen({ kind: 'list' });
            changed = true;
            break;
          default: this.#screen = { ...screen, uncertain: true };
        }
      });
    if (changed) await this.refreshList();
  };

  retryOpen = async (): Promise<void> => {
    if (!this.#blocked() && this.#screen.kind === 'read-failed') await this.#readSource(this.#screen.id);
  };

  reload = async (): Promise<void> => {
    const form = this.#screen;
    if (this.#blocked() || !this.canReload || form.kind !== 'form' || form.target.kind !== 'edit') return;
    await this.#readSource(form.target.id, form);
  };

  useChecked = (): void => {
    const form = this.#screen;
    if (this.#blocked() || form.kind !== 'form' || form.feedback.kind !== 'uncertain' || !form.feedback.checked) return;
    const checked = form.feedback.checked;
    this.#setScreen({ ...form, draft: checked.draft, target: { kind: 'edit', ...checked }, feedback: { kind: 'none' }, reloadFailed: false });
  };

  back = async (): Promise<void> => {
    this.#cancelValidation();
    if (this.#blocked() || this.#screen.kind === 'list') return;
    const missing = this.#screen.kind === 'missing' || (this.#screen.kind === 'form' && this.#screen.feedback.kind === 'missing');
    const syncOutdated = (this.#screen.kind === 'setup' || this.#screen.kind === 'sync')
      && (this.sync.view.issue === 'source_not_found' || this.sync.view.configurationChanged);
    this.#setScreen({ kind: 'list' });
    if (missing || syncOutdated) await this.refreshList();
  };

  change(field: EditableSkillSourceField, value: string): void {
    const form = this.#screen;
    if (this.#blocked() || form.kind !== 'form' || form.feedback.kind === 'missing') return;
    const draft = sourceStrategies.forType(form.target.type).change(form.draft, field, value, form.setup);
    if (draft === form.draft) return;
    const target = form.target.kind === 'create'
      ? { ...form.target, check: form.target.check.kind === 'invalid' ? this.#clearField(form.target.check, field) : { kind: 'unchecked' as const } }
      : form.target;
    this.#setScreen({ ...form, target, draft, feedback: this.#feedbackAfterChange(form.feedback, field) });
  }

  chooseConnection = (connection: SourceConnection): void => {
    const form = this.#screen;
    if (this.#blocked()) return;
    if (form.kind === 'connection') {
      this.#screen = { ...form, form: this.#withSetupConnection(form.form, connection) };
      return;
    }
    if (form.kind !== 'form' || form.setup || form.feedback.kind === 'missing') return;
    const strategy = sourceStrategies.forType(form.target.type);
    for (const [field, value] of strategy.connectionEdits(form.draft, connection)) this.change(field, value);
  };

  changeAccess = (access: string): void => {
    const form = this.#screen;
    if (this.#blocked() || form.kind !== 'form' || form.setup || form.feedback.kind === 'missing') return;
    const draft = sourceStrategies.forType(form.target.type).changeAccess(form.draft, access);
    if (draft === form.draft) return;
    const feedback = form.feedback.kind === 'invalid' ? { kind: 'none' as const } : this.#feedbackAfterChange(form.feedback, 'access');
    this.#setScreen({ ...form, draft, feedback });
  };

  configureConnection = (connection: SourceConnection | undefined): void => {
    const screen = this.#screen;
    if (this.#blocked() || screen.kind !== 'connection' || !connection) return;
    if (!sourceStrategies.forType(screen.form.target.type).matchesConnection(screen.form.draft, connection)) return;
    this.#screen = this.#withSetupConnection(screen.form, connection);
  };

  #withSetupConnection(form: Form, connection: SourceConnection): Form {
    if (form.target.kind !== 'create') return form;
    const draft = sourceStrategies.forType(form.target.type).withSetupConnection(form.draft, connection);
    if (draft === form.draft) return form;
    return {
      ...form,
      target: { ...form.target, check: { kind: 'unchecked' } },
      draft,
      feedback: { kind: 'none' }
    };
  }

  validate = async (): Promise<void> => {
    const form = this.#screen;
    if (this.#blocked() || !this.canCheck || form.kind !== 'form' || form.target.kind !== 'create') return;
    const { target } = form;
    const validation = new AbortController();
    this.#validation = validation;
    const checking: Form = { ...form, feedback: { kind: 'none' } };
    this.#screen = { ...checking, target: { ...target, check: { kind: 'unchecked' } } };
    await this.#run('validate', () => this.api.validate(sourceStrategies.forType(target.type).definitionFrom(form.draft), validation.signal),
      () => { this.#screen = { ...checking, target: { ...target, check: { kind: 'checked' } } }; },
      (failure) => {
        this.#screen = failure.kind === 'repository'
          ? { ...checking, target: { ...target, check: { kind: 'unchecked' } }, feedback: { ...failure, operation: 'check' } }
          : { ...checking, target: { ...target, check: failure.kind === 'invalid' ? failure : { kind: 'unavailable' } } };
      },
      validation.signal);
    if (this.#validation === validation) this.#validation = undefined;
  };

  save = async (): Promise<void> => {
    const form = this.#screen;
    if (this.#blocked() || !this.canSave || form.kind !== 'form') return;
    const { target } = form;
    const definition = sourceStrategies.forType(target.type).definitionFrom(form.draft);
    const saving: Form = { ...form, feedback: { kind: 'none' }, reloadFailed: false, verifyList: false };
    this.#screen = saving;
    this.#sync.select(null);
    await this.#run('save', () => target.kind === 'create'
      ? this.api.create(definition)
      : this.api.replace(target.id, { ...definition, expected_configuration_version: target.revision }),
    (source) => {
      const row = rowFrom(source);
      this.#reconcile(source);
      this.#setScreen(form.setup
        ? { kind: 'setup', step: 'review', source: row }
        : editorFrom(row, { kind: 'saved' }, false));
    }, (failure) => {
      const nextTarget = target.kind === 'create' && (failure.kind === 'invalid' || failure.kind === 'repository')
        ? { ...target, check: { kind: 'unchecked' as const } }
        : target;
      this.#setScreen({ ...saving, target: nextTarget, feedback: this.#saveFeedback(failure, target) });
    });
  };

  dispose = (): void => {
    this.#disposed = true;
    this.#cancelValidation();
    this.#pending = null;
    this.#sync.dispose();
    this.#clearData();
  };

  #loseAccess = (access: SyncAccessLoss): void => {
    this.#access = access;
    this.#sync.dispose();
    this.#clearData();
  };

  #cancelValidation(): void {
    if (this.#pending !== 'validate') return;
    this.#validation?.abort();
    this.#validation = undefined;
    this.#pending = null;
  }

  #blocked(): boolean {
    return this.#disposed || this.pending !== null || this.#access !== null;
  }

  #clearData(): void {
    this.#notice = '';
    this.#inventory = { kind: 'loading' };
    this.#setScreen({ kind: 'list' });
  }

  #setScreen(screen: Screen): void {
    this.#screen = screen;
    const source = screen.kind === 'setup' || screen.kind === 'sync' ? screen.source : null;
    this.#sync.select(source ? { id: source.id, revision: source.revision } : null, source !== null);
  }

  #startVerification(): boolean {
    const form = this.#screen;
    if (form.kind !== 'form' || form.target.kind !== 'create' || form.feedback.kind !== 'uncertain') return false;
    this.#screen = { ...form, verifyList: true };
    return true;
  }

  async #readSource(id: string, form?: Form): Promise<void> {
    this.#screen = form ? { ...form, reloadFailed: false } : { kind: 'opening', id };
    if (!form) this.#sync.select(null);
    await this.#run('detail', () => this.api.get(id),
      (source) => {
        this.#reconcile(source);
        this.#setScreen(form?.feedback.kind === 'uncertain'
          ? { ...form, feedback: { kind: 'uncertain', checked: rowFrom(source) }, reloadFailed: false }
          : editorFrom(rowFrom(source), { kind: 'none' }, form?.setup ?? false));
      },
      (failure) => {
        if (!form) this.#setScreen({ kind: failure.kind === 'missing' ? 'missing' : 'read-failed', id });
        else if (failure.kind === 'missing') this.#setScreen({ ...form, feedback: { kind: 'missing' } });
        else this.#setScreen({ ...form, reloadFailed: true });
      });
  }

  #removeSource(id: string, notice: string): void {
    const inventory = this.#inventory;
    if (inventory.kind === 'ready') this.#inventory = { ...inventory, items: inventory.items.filter((item) => item.id !== id) };
    this.#notice = notice;
    this.#setScreen({ kind: 'list' });
  }

  #reconcile(source: SkillSource): void {
    const row = rowFrom(source);
    const list = this.#inventory;
    if (list.kind === 'ready') {
      const items = list.items.some((item) => item.id === row.id)
        ? list.items.map((item) => item.id === row.id ? row : item)
        : [...list.items, row];
      this.#inventory = { ...list, items };
    }
  }

  #feedbackAfterChange(feedback: Feedback, field: keyof SkillSourceDraft): Feedback {
    if (feedback.kind === 'saved' || feedback.kind === 'repository') return { kind: 'none' };
    return feedback.kind === 'invalid' ? this.#clearField(feedback, field) : feedback;
  }

  #clearField(issues: SkillSourceIssues, field: keyof SkillSourceDraft): SkillSourceIssues {
    const fields = { ...issues.fields };
    delete fields[field];
    return { ...issues, fields };
  }

  #saveFeedback(failure: SkillSourceFailure, target: Target): Feedback {
    if (failure.kind === 'invalid') return failure;
    if (failure.kind === 'repository') return { ...failure, operation: 'save' };
    if (target.kind === 'edit' && (failure.kind === 'missing' || failure.kind === 'conflict')) return { kind: failure.kind };
    return { kind: 'uncertain' };
  }

  async #run<T>(kind: Pending, send: () => Promise<T>, apply: (result: T) => void, fail: (failure: SkillSourceFailure) => void, signal?: AbortSignal): Promise<void> {
    this.#pending = kind;
    try {
      const result = await send();
      if (!signal?.aborted && !this.#disposed && !this.#access) apply(result);
    } catch (error) {
      if (signal?.aborted || this.#disposed || this.#access) return;
      const failure = this.interpret(error);
      if (failure.kind === 'signin' || failure.kind === 'forbidden') this.#loseAccess(failure.kind);
      else fail(failure);
    } finally {
      if (!signal?.aborted) this.#pending = null;
    }
  }
}
