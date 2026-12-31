import type { NamespaceDeletion } from '#lib/components/deletion-review/domain/review.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import type { NamespaceAdministration } from '#lib/admin/filesystem/namespaces-port.js';
import { createNamespaceSchema, type SharedNamespace } from '#lib/admin/filesystem/domain/namespaces.js';

export class NamespaceManagementState {
  private entries = $state.raw<SharedNamespace[]>([]);
  private activated = $state(false);
  private editorVisible = $state(false);
  private deletion = $state.raw<NamespaceDeletion | null>(null);
  private selectedId = $state<string | null>(null);
  private draftName = $state('');
  private draftDescription = $state('');
  private rootRevision = $state<number | null>(null);
  private revision = $state<number | null>(null);
  private pending = $state(false);
  private loading = $state(false);
  private message = $state('');
  private conflicted = $state(false);
  private inventoryUnavailable = $state(false);
  private identityFingerprint: string | undefined;
  private generation = 0;
  private disposed = false;

  constructor(private readonly api: NamespaceAdministration) {}

  get namespaces(): readonly SharedNamespace[] { return structuredClone(this.entries); }
  get editorOpen(): boolean { return this.editorVisible; }
  get selected(): string | null { return this.deletion?.namespace_id ?? this.selectedId; }
  get deleting(): NamespaceDeletion | null { return this.deletion; }
  get canOpenEditor(): boolean { return !this.busy && !this.deletion && !this.disposed; }
  get canDelete(): boolean {
    return this.canOpenEditor && !this.editorOpen && !this.needsReload;
  }
  get name(): string { return this.draftName; }
  get description(): string { return this.draftDescription; }
  get busy(): boolean { return this.pending || this.loading; }
  get error(): string { return this.message; }
  get conflict(): boolean { return this.conflicted; }
  get inventoryLoaded(): boolean { return this.activated && !this.inventoryUnavailable; }
  get needsReload(): boolean { return this.inventoryUnavailable; }
  get canSave(): boolean { return this.editorOpen && !this.disposed && !this.busy && !this.conflicted && createNamespaceSchema.safeParse({ name: this.draftName }).success; }
  ensureLoaded = (): Promise<void> => this.activated ? Promise.resolve() : this.load();

  requestReload = (): void => {
    if (!this.canOpenEditor || this.editorOpen) return;
    void this.load();
  };

  observeAccountIdentity = (identity: import('#lib/header/accountIdentity.js').HeaderAccountIdentityState): void => {
    const fingerprint = JSON.stringify(identity.kind === 'visible' ? ['visible', identity.hiddenValues.id] : ['hidden']);
    if (this.disposed || fingerprint === this.identityFingerprint) return;
    const previous = this.identityFingerprint;
    this.identityFingerprint = fingerprint;
    if (previous !== undefined) {
      if (this.activated) void this.load();
      else ++this.generation;
    }
  };

  load = async (notice = '', deletedId?: string): Promise<void> => {
    if (this.disposed) return;
    this.activated = true;
    this.pending = false;
    const generation = ++this.generation;
    this.loading = true;
    this.inventoryUnavailable = true;
    this.entries = [];
    this.message = notice;
    this.deletion = null;
    this.clearDraft();
    try {
      const entries = await this.api.list();
      if (this.disposed || generation !== this.generation) return;
      this.entries = deletedId ? entries.filter((entry) => entry.id !== deletedId) : entries;
      this.inventoryUnavailable = false;
    } catch {
      if (!this.disposed && generation === this.generation) {
        this.message = deletedId ? 'Namespace deleted. Could not reload shared namespaces.'
          : notice ? notice + ' Could not reload shared namespaces.' : 'Could not load shared namespaces.';
      }
    } finally {
      if (!this.disposed && generation === this.generation) this.loading = false;
    }
  };

  private clearDraft(): void {
    this.editorVisible = false;
    this.selectedId = null;
    this.draftName = '';
    this.draftDescription = '';
    this.rootRevision = null;
    this.revision = null;
    this.conflicted = false;
  }

  beginCreate = (): void => {
    if (!this.canOpenEditor) return;
    ++this.generation;
    this.clearDraft();
    this.message = '';
    this.editorVisible = true;
  };

  beginEdit = (id: string): void => {
    if (!this.canOpenEditor) return;
    const entry = this.entries.find((item) => item.id === id);
    if (!entry) return;
    ++this.generation;
    this.clearDraft();
    this.message = '';
    this.editorVisible = true;
    this.selectedId = entry.id;
    this.draftName = entry.name;
    this.draftDescription = entry.description;
    this.rootRevision = entry.root_revision;
    this.revision = entry.revision;
  };

  beginDelete = (id: string): void => {
    if (!this.canDelete) return;
    const entry = this.entries.find((item) => item.id === id);
    if (!entry) return;
    this.message = '';
    this.deletion = {
      operation: 'delete_namespace', namespace_id: entry.id,
      expected_revision: entry.revision, expected_root_revision: entry.root_revision
    };
  };

  cancelDelete = (): void => {
    if (!this.busy && !this.disposed) this.deletion = null;
  };

  deleted = (): void => {
    if (!this.deletion || this.disposed) return;
    void this.load('', this.deletion.namespace_id);
  };

  staleDeletion = (message: string): void => {
    if (this.deletion) void this.load(message);
  };

  closeEditor = (): void => {
    if (this.busy || this.disposed || !this.editorOpen) return;
    ++this.generation;
    this.clearDraft();
    this.message = '';
  };

  changeName = (name: string): void => { if (this.editorOpen && !this.disposed && !this.busy) this.draftName = name; };

  changeDescription = (description: string): void => { if (this.editorOpen && !this.disposed && !this.busy) this.draftDescription = description; };

  refreshConflict = async (): Promise<void> => {
    if (!this.editorOpen || this.disposed || !this.conflicted || this.busy || !this.selectedId) return;
    const generation = ++this.generation;
    const id = this.selectedId;
    this.loading = true;
    try {
      const entries = await this.api.list();
      if (this.disposed || generation !== this.generation) return;
      this.entries = entries;
      this.inventoryUnavailable = false;
      const entry = entries.find((item) => item.id === id);
      if (!entry) { this.clearDraft(); this.message = 'Namespace unavailable.'; return; }
      this.revision = entry.revision;
      this.rootRevision = entry.root_revision;
      this.conflicted = false;
      this.message = '';
    } catch {
      if (!this.disposed && generation === this.generation) this.message = 'Could not refresh shared namespaces.';
    } finally {
      if (!this.disposed && generation === this.generation) this.loading = false;
    }
  };

  save = async (): Promise<void> => {
    if (!this.canSave) return;
    const generation = this.generation;
    const id = this.selectedId;
    const input = createNamespaceSchema.parse({ name: this.draftName, ...(this.draftDescription ? { description: this.draftDescription } : {}) });
    this.pending = true;
    this.message = '';
    try {
      const result = id && this.revision !== null && this.rootRevision !== null
        ? await this.api.update(id, { ...input, description: this.draftDescription, expected_revision: this.revision, expected_root_revision: this.rootRevision })
        : await this.api.create(input);
      if (this.disposed || generation !== this.generation) return;
      this.reconcile(result);
      this.clearDraft();
    } catch (error) {
      if (this.disposed || generation !== this.generation) return;
      this.conflicted = error instanceof HttpError && error.status === 409 && id !== null;
      this.message = this.conflicted
        ? 'Namespace changed. Refresh before reapplying your changes.'
        : error instanceof HttpError && error.status === 409
          ? 'A shared namespace with this name already exists.'
          : 'Could not save shared namespace.';
    } finally {
      if (!this.disposed && generation === this.generation) this.pending = false;
    }
  };

  private reconcile(entry: SharedNamespace): void {
    this.entries = [...this.entries.filter((item) => item.id !== entry.id), entry].sort((left, right) => left.name.localeCompare(right.name));
  }

  dispose = (): void => {
    this.disposed = true;
    this.inventoryUnavailable = false;
    ++this.generation;
    this.entries = [];
    this.pending = false;
    this.loading = false;
    this.message = '';
    this.deletion = null;
    this.clearDraft();
  };
}
