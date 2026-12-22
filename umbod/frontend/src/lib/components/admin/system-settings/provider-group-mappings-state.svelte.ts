import { SvelteMap, SvelteSet } from 'svelte/reactivity';
import type { GroupCatalogue } from '#lib/admin/groups/port.js';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import {
  providerGroupMappingListSchema,
  type ProviderGroupMapping,
  type ProviderGroupMappings
} from '#lib/admin/system-settings/domain/provider-group-mappings.js';
import type { ProviderGroupMappingsAdministration } from '#lib/admin/system-settings/provider-group-mappings-port.js';

type Row = Readonly<{ id: number; mapping: Readonly<ProviderGroupMapping> }>;
type MappingForm = Readonly<(
  { kind: 'add' } | { kind: 'edit'; id: number }
) & { mapping: Readonly<ProviderGroupMapping> }>;
type Override = Extract<ProviderGroupMappings, { source: 'admin_override' }>;
type Interaction = { kind: 'reset'; target: Override } | MappingForm | { kind: 'remove'; target: Row };
type Proposal = { kind: 'valid'; rows: readonly Row[] } | { kind: 'invalid'; message: string } | { kind: 'incomplete' };
type Request = { kind: 'read' } | { kind: 'write'; rows: readonly Row[] };
type GroupOption = { value: string; label: string; disabled?: boolean };
type Catalogue = { kind: 'loading' | 'failed' } | { kind: 'ready'; options: GroupOption[]; ids: ReadonlySet<string> };
type Failure = { kind: 'read' | 'write' | 'conflict' | 'access'; message: string };
type Saved = { snapshot: ProviderGroupMappings; rows: readonly Row[] };
type Response = { snapshot: ProviderGroupMappings; conflict: boolean };

function mappingKey(mapping: ProviderGroupMapping): string {
  return JSON.stringify([mapping.external_value, mapping.group_id]);
}

function matches(snapshot: ProviderGroupMappings, rows: readonly Row[]): boolean {
  return snapshot.source === 'admin_override' && snapshot.mappings.length === rows.length
    && rows.every(({ mapping }, index): boolean => mappingKey(mapping) === mappingKey(snapshot.mappings[index]));
}

function hasUnregisteredGroup(body: unknown): boolean {
  if (!body || typeof body !== 'object' || !('detail' in body) || !Array.isArray(body.detail)) return false;
  return body.detail.some((issue: unknown): boolean =>
    !!issue && typeof issue === 'object' && 'type' in issue && issue.type === 'unregistered_group'
  );
}

export class ProviderGroupMappingsState {
  #saved = $state.raw<Saved>();
  #interaction = $state.raw<Interaction>();
  #catalogue = $state.raw<Catalogue>({ kind: 'loading' });
  #failure = $state.raw<Failure>();
  #success = $state<string>();
  #unconfirmed = $state.raw<readonly Row[]>();
  #pending = $state.raw<AbortController>();
  #catalogueRequest: AbortController | undefined;
  #nextRowId = 0;

  constructor(
    private readonly settings: ProviderGroupMappingsAdministration,
    private readonly groups: Pick<GroupCatalogue, 'list'>
  ) {}

  get ready(): boolean { return this.#saved !== undefined; }
  get saving(): boolean { return this.#pending !== undefined && this.#interaction !== undefined; }
  get loading(): boolean { return !this.ready && !this.#failure; }
  get failure(): string | undefined { return this.accessLost || this.canRetry ? this.#failure?.message : undefined; }
  get writeFailure(): string | undefined {
    return this.#failure?.kind === 'write' || this.#failure?.kind === 'conflict' ? this.#failure.message : undefined;
  }
  get accessLost(): boolean { return this.#failure?.kind === 'access'; }
  get conflict(): boolean { return this.#failure?.kind === 'conflict'; }
  get canEditForm(): boolean { return this.editable && !this.conflict && !this.#unconfirmed; }
  get success(): string | undefined { return this.#success; }
  get canRetry(): boolean { return this.#failure?.kind === 'read'; }
  get catalogueStatus(): Catalogue['kind'] { return this.#catalogue.kind; }
  get editable(): boolean { return this.ready && !this.#pending && !this.resetTarget && this.#catalogue.kind === 'ready'; }
  get rows(): readonly Row[] { return this.#saved?.rows ?? []; }
  get hasOverride(): boolean { return this.#saved?.snapshot.source === 'admin_override'; }
  get resetTarget(): Override | undefined {
    return this.#interaction?.kind === 'reset' ? this.#interaction.target : undefined;
  }
  get removalTarget(): Row | undefined {
    return this.#interaction?.kind === 'remove' ? this.#interaction.target : undefined;
  }
  get form(): MappingForm | undefined {
    const interaction = this.#interaction;
    return interaction?.kind === 'add' || interaction?.kind === 'edit' ? interaction : undefined;
  }
  #proposal = $derived.by((): Proposal => {
    const rows = this.#unconfirmed ?? this.#proposedRows();
    if (!rows || this.conflict || this.#catalogue.kind !== 'ready') return { kind: 'incomplete' };
    const result = providerGroupMappingListSchema.safeParse(rows.map(({ mapping }) => mapping));
    if (!result.success) {
      return { kind: 'invalid', message: result.error.issues[0]?.message ?? 'Check the mapping before saving.' };
    }
    const { ids } = this.#catalogue;
    const unavailable = result.data.find(({ group_id }): boolean => !ids.has(group_id));
    if (unavailable) {
      return { kind: 'invalid', message: `Target group ${unavailable.group_id} is unavailable.` };
    }
    return { kind: 'valid', rows };
  });

  get validationMessage(): string | undefined { return this.#proposal.kind === 'invalid' ? this.#proposal.message : undefined; }
  get canSubmit(): boolean { return this.editable && this.#proposal.kind === 'valid'; }

  start = (): void => {
    this.closeInteraction();
    void this.load();
    void this.loadGroups();
  };

  load = async (): Promise<void> => {
    if (this.#pending || this.#interaction || this.#failure?.kind === 'access') return;
    await this.#request({ kind: 'read' });
  };

  loadGroups = async (): Promise<void> => {
    if (this.#catalogueRequest || this.#failure?.kind === 'access') return;
    const request = new AbortController();
    this.#catalogueRequest = request;
    this.#catalogue = { kind: 'loading' };
    try {
      const groups = await this.groups.list();
      if (request.signal.aborted) return;
      this.#catalogue = {
        kind: 'ready',
        options: groups.map(({ group_id, label }): GroupOption => ({ value: group_id, label: `${label} (${group_id})` })),
        ids: new SvelteSet(groups.map(({ group_id }): string => group_id))
      };
    } catch (error) {
      if (!request.signal.aborted && !this.handleAccessLoss(error)) this.#catalogue = { kind: 'failed' };
    } finally {
      if (!request.signal.aborted) this.#catalogueRequest = undefined;
    }
  };

  groupOptions(groupId: string): readonly Readonly<GroupOption>[] {
    const label = groupId || 'Select a group';
    if (this.#catalogue.kind !== 'ready') return [{ value: groupId, label, disabled: true }];
    if (this.#catalogue.ids.has(groupId)) return [...this.#catalogue.options];
    return [{ value: groupId, label: groupId ? `${groupId} (unavailable)` : label, disabled: true }, ...this.#catalogue.options];
  }

  groupLabel(groupId: string): string {
    if (this.#catalogue.kind !== 'ready') return groupId;
    return this.#catalogue.options.find(({ value }): boolean => value === groupId)?.label ?? `${groupId} (unavailable)`;
  }

  openAdd = (): void => {
    if (!this.editable || this.#interaction) return;
    this.#interaction = { kind: 'add', mapping: { external_value: '', group_id: '' } };
  };

  openEdit(id: number): void {
    if (!this.editable || this.#interaction) return;
    const row = this.rows.find((candidate): boolean => candidate.id === id);
    if (row) this.#interaction = { kind: 'edit', id, mapping: row.mapping };
  }

  changeForm(field: keyof ProviderGroupMapping, value: string): void {
    const form = this.form;
    if (!form || !this.canEditForm || form.mapping[field] === value) return;
    this.#interaction = { ...form, mapping: { ...form.mapping, [field]: value } };
    if (this.#failure?.kind === 'write') this.#failure = undefined;
  }

  requestReset = (): void => {
    const target = this.#saved?.snapshot;
    if (target?.source !== 'admin_override' || this.#interaction || this.#pending) return;
    this.#success = undefined;
    this.#interaction = { kind: 'reset', target };
  };

  refreshAfterReview = async (message?: string): Promise<void> => {
    this.closeInteraction();
    this.#saved = undefined;
    if (await this.#request({ kind: 'read' })) this.#success = message;
  };

  requestRemoval(id: number): void {
    if (!this.editable || this.#interaction) return;
    const target = this.rows.find((row): boolean => row.id === id);
    if (target) this.#interaction = { kind: 'remove', target };
  }

  closeInteraction = (): void => {
    if (this.saving) return;
    this.#interaction = undefined;
    this.#unconfirmed = undefined;
    if (this.writeFailure) this.#failure = undefined;
  };

  submit = async (): Promise<boolean> => {
    const proposal = this.#proposal;
    const interaction = this.#interaction;
    if (!this.editable || !interaction || proposal.kind !== 'valid') return false;
    if (interaction.kind === 'add' && !this.#unconfirmed) this.#nextRowId += 1;
    this.#success = undefined;
    const saved = await this.#request({ kind: 'write', rows: proposal.rows });
    if (!saved) return false;
    this.closeInteraction();
    this.#success = interaction.kind === 'remove' ? 'Mapping deleted.' : 'Mapping saved.';
    return true;
  };

  dispose = (): void => {
    this.#interaction = undefined;
    this.#pending?.abort();
    this.#catalogueRequest?.abort();
    this.#pending = undefined;
    this.#catalogueRequest = undefined;
    this.#saved = undefined;
    this.#success = undefined;
    this.#unconfirmed = undefined;
    this.#catalogue = { kind: 'loading' };
    if (!this.accessLost) this.#failure = undefined;
  };

  #proposedRows(): readonly Row[] | undefined {
    const interaction = this.#interaction;
    if (!interaction || interaction.kind === 'reset') return undefined;
    if (interaction.kind === 'remove') return this.rows.filter(({ id }): boolean => id !== interaction.target.id);
    if (!providerGroupMappingListSchema.safeParse([interaction.mapping]).success) return undefined;
    if (interaction.kind === 'add') return [...this.rows, { id: this.#nextRowId, mapping: interaction.mapping }];
    const current = this.rows.find(({ id }): boolean => id === interaction.id);
    if (!current || mappingKey(current.mapping) === mappingKey(interaction.mapping)) return undefined;
    return this.rows.map((row): Row => row === current ? { ...row, mapping: interaction.mapping } : row);
  }

  async #request(operation: Request): Promise<boolean> {
    const request = new AbortController();
    this.#pending = request;
    this.#failure = undefined;
    try {
      const result = await this.#send(operation, request.signal);
      if (request.signal.aborted || !result) return false;
      const { snapshot, conflict } = result;
      const known = operation.kind === 'write' && !conflict ? operation.rows : this.rows;
      const ids = new SvelteMap(known.map(({ id, mapping }) => [mappingKey(mapping), id]));
      this.#saved = {
        snapshot,
        rows: snapshot.mappings.map((mapping): Row => ({ id: ids.get(mappingKey(mapping)) ?? this.#nextRowId++, mapping }))
      };
      if (conflict) {
        this.#failure = { kind: 'conflict', message: 'Group mappings changed while this dialog was open. Close it and review the latest mappings.' };
        void this.loadGroups();
      }
      return !conflict;
    } catch (error) {
      if (!request.signal.aborted && !this.handleAccessLoss(error)) {
        if (operation.kind === 'read') this.#failure = { kind: 'read', message: 'Could not load provider group mappings.' };
        else this.#failure = { kind: 'write', message: 'Could not check the latest group mappings. Try again.' };
      }
      return false;
    } finally {
      if (!request.signal.aborted) this.#pending = undefined;
    }
  }

  async #send(operation: Request, signal: AbortSignal): Promise<Response | undefined> {
    const baseline = this.#saved?.snapshot;
    if (operation.kind === 'read') return { snapshot: await this.settings.get(signal), conflict: false };
    if (!baseline) return undefined;
    if (this.#unconfirmed) {
      const latest = await this.settings.get(signal);
      signal.throwIfAborted();
      if (matches(latest, operation.rows)) return { snapshot: latest, conflict: false };
      if (latest.revision !== baseline.revision) return { snapshot: latest, conflict: true };
    }
    try {
      const snapshot = await this.settings.update({
        operation: 'set', expected_revision: baseline.revision, mappings: operation.rows.map(({ mapping }) => mapping)
      }, signal);
      return { snapshot, conflict: false };
    } catch (error) {
      if (signal.aborted || this.handleAccessLoss(error)) return undefined;
      if (error instanceof HttpError && error.status === 409) return this.#refreshConflict(signal);
      this.#recordWriteFailure(error, operation.rows);
      return undefined;
    }
  }

  async #refreshConflict(signal: AbortSignal): Promise<Response | undefined> {
    try {
      return { snapshot: await this.settings.get(signal), conflict: true };
    } catch (error) {
      if (signal.aborted || this.handleAccessLoss(error)) return undefined;
      this.#saved = undefined;
      this.#interaction = undefined;
      this.#unconfirmed = undefined;
      this.#failure = { kind: 'read', message: 'Group mappings changed. Try again to load and review the latest mappings.' };
      void this.loadGroups();
      return undefined;
    }
  }

  #recordWriteFailure(error: unknown, rows: readonly Row[]): void {
    if (error instanceof HttpError && error.status === 422) {
      this.#unconfirmed = undefined;
      const refreshGroups = hasUnregisteredGroup(error.body);
      this.#failure = {
        kind: 'write',
        message: refreshGroups ? 'The mappings were not saved. Check that each target group is registered.' : 'The mappings were not saved. Check the mapping values.'
      };
      if (refreshGroups) void this.loadGroups();
      return;
    }
    this.#unconfirmed = rows;
    this.#failure = { kind: 'write', message: 'Could not confirm that your changes were saved. Try again.' };
  }

  handleAccessLoss = (error: unknown): boolean => {
    const signInNeeded = error instanceof AuthenticationRequiredError;
    if (!signInNeeded && !(error instanceof HttpError && error.status === 403)) return false;
    this.dispose();
    this.#failure = {
      kind: 'access',
      message: signInNeeded ? 'Sign in again to access system settings.' : 'You do not have permission to access system settings.'
    };
    return true;
  };
}
