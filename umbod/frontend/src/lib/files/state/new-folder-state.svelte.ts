import type { FilesApi } from '../api';
import { createFolderSchema } from '../domain/schemas';
import { folderFailure, readFailure } from '../errors';
import type { FilesState } from './files-state.svelte';

export class NewFolderState {
  open = $state(false);
  inherit = $state(true);

  get supportsInheritance(): boolean {
    const visibility = this.files.node?.visible_to;
    return this.files.createDirectoryAllowed && (visibility?.type === 'namespace'
      ? visibility.kind === 'shared'
      : this.files.selectedNamespace?.kind === 'shared');
  }

  changeInheritance = (inherit: boolean): void => {
    if (!this.pending && this.supportsInheritance) this.inherit = inherit;
  };

  name = $state('');
  private descriptionValue = $state('');
  get description(): string { return this.descriptionValue; }
  changeDescription = (value: string): void => { if (!this.pending) this.descriptionValue = value; };
  error = $state('');
  pending = $state(false);
  uncertain = $state(false);
  private readonly blockedParents = new Set<string>();
  private readonly pendingParents = new Set<string>();
  private parentId: string | undefined;
  private generation = 0;
  private disposed = false;

  constructor(private readonly api: FilesApi, private readonly files: FilesState) {}

  navigate = (): void => {
    ++this.generation;
    this.open = false;
    this.name = '';
    this.descriptionValue = '';
    this.error = '';
    this.parentId = undefined;
    this.pending = false;
    this.uncertain = false;
  };

  show = (): void => {
    const target = this.files.creationTarget();
    if (!target || this.disposed || !this.files.createDirectoryAllowed) return;
    this.inherit = true;
    this.parentId = target.parentId;
    this.pending = this.pendingParents.has(target.parentId);
    this.uncertain = this.blockedParents.has(target.parentId);
    this.error = this.uncertain ? 'Reload this folder before trying again.' : '';
    this.open = true;
  };

  changeName = (name: string): void => {
    if (!this.pending) this.name = name;
  };

  cancel = (): void => {
    if (!this.pending) this.open = false;
  };

  reload = async (): Promise<void> => {
    const parentId = this.files.node?.id;
    this.navigate();
    await this.files.reload();
    if (parentId && this.files.node?.id === parentId && this.files.phase === 'ready') this.blockedParents.delete(parentId);
  };

  submit = async (): Promise<void> => {
    const target = this.files.creationTarget();
    if (this.disposed || !this.files.createDirectoryAllowed || !this.open || !target || this.parentId !== target.parentId || this.pendingParents.has(target.parentId) || this.blockedParents.has(target.parentId)) return;
    const parsed = createFolderSchema.safeParse({
      name: this.name,
      ...(this.supportsInheritance ? { inheritance: this.inherit ? 'inherit' : 'independent' } : {}),
      metadata: { content_type: {}, attributes: this.description ? { description: this.description } : {} }
    });
    if (!parsed.success) {
      this.error = 'Enter a folder name without path separators.';
      return;
    }
    const generation = this.generation;
    this.pendingParents.add(target.parentId);
    this.pending = true;
    this.error = '';
    try {
      const { inheritance, ...node } = await this.api.filesystem.createFolder(target.parentId, parsed.data);
      if (node.kind !== 'directory' || node.parent_id !== target.parentId || inheritance !== (parsed.data.inheritance ?? 'inherit')) throw new Error('Unexpected folder creation result');
      if (!this.disposed) await this.files.acceptCreated(target.parentId, target.generation, node);
      if (this.disposed || generation !== this.generation) return;
      this.name = '';
      this.descriptionValue = '';
      this.open = false;
    } catch (error) {
      const failure = folderFailure(error);
      if (failure.uncertain) {
        this.blockedParents.add(target.parentId);
        if (this.parentId === target.parentId && !this.disposed) this.uncertain = true;
      }
      if (this.disposed || generation !== this.generation) return;
      this.error = failure.message;
      this.uncertain = failure.uncertain;
      if (readFailure(error) === 'denied' && this.files.node?.id === target.parentId) {
        await this.files.reload();
        if (generation === this.generation && !this.files.createDirectoryAllowed) this.open = false;
      }
    } finally {
      this.pendingParents.delete(target.parentId);
      if (!this.disposed && this.parentId === target.parentId) this.pending = false;
    }
  };

  dispose = (): void => {
    this.disposed = true;
    ++this.generation;
  };
}
