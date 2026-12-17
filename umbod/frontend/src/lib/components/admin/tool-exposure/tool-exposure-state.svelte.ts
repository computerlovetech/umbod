import type { CatalogueGroup } from '#lib/admin/groups/domain/schemas.js';
import type { GroupCatalogue } from '#lib/admin/groups/port.js';
import {
  ToolExposureConflictError, ToolExposureRejectedError,
  type Exposure, type ExposureMode, type ToolExposureAdapter
} from '#lib/admin/tool-exposure.js';

type Policy = Exposure['policy'];
const modeOptions = [
  { value: 'direct', label: 'Direct' },
  { value: 'deferred', label: 'Deferred' },
  { value: 'code_mode', label: 'Code Mode' }
] as const;
type ModeOption = (typeof modeOptions)[number];

export function supportedModes(modes?: readonly ExposureMode[]): readonly ModeOption[] {
  return modeOptions.filter(({ value }) => !modes || modes.includes(value));
}

const defaults: Policy = { mode: 'direct', groups: {} };

function samePolicy(left: Policy, right: Policy): boolean {
  return left.mode === right.mode && Object.keys(left.groups).length === Object.keys(right.groups).length &&
    Object.entries(left.groups).every(([id, rule]) => Object.hasOwn(right.groups, id) && rule.mode === right.groups[id].mode);
}

export class ToolExposureState {
  private readonly controller = new AbortController();
  private saved = $state.raw<Exposure>();
  private registered = $state.raw<CatalogueGroup[]>([]);
  draft = $state.raw<Policy>(defaults);
  loading = $state(false);
  saving = $state(false);
  reloadRequired = $state(false);
  message = $state('');
  ready = $derived(Boolean(this.saved) && !this.loading);
  locked = $derived(this.saving || this.reloadRequired);
  canSave = $derived(this.ready && !this.locked && this.saved && !samePolicy(this.draft, this.saved.policy));
  private options = $derived(this.registered.map(({ group_id, label }) => ({
    value: group_id, label: label && label !== group_id ? label + ' · ' + group_id : group_id
  })));
  available = $derived(this.options.filter(({ value }) => value.length > 0 && !Object.hasOwn(this.draft.groups, value)));

  groupLabel(group: string): string {
    return this.options.find(({ value }) => value === group)?.label ?? group;
  }

  readonly modes: readonly ModeOption[];
  readonly canReset: boolean;

  constructor(
    private readonly adapter: ToolExposureAdapter,
    private readonly groups?: Pick<GroupCatalogue, 'list'>,
    modes?: readonly ExposureMode[],
    private readonly handleAccessLoss?: (error: unknown) => boolean
  ) {
    this.modes = supportedModes(modes);
    this.canReset = this.modes.some(({ value }) => value === defaults.mode);
  }

  dispose = (): void => this.controller.abort();

  load = async (): Promise<void> => {
    if (this.loading || this.saving) return;
    this.loading = true;
    this.message = '';
    try {
      const [saved, groups] = await Promise.all([this.adapter.read(this.controller.signal), this.groups?.list() ?? []]);
      if (this.controller.signal.aborted) return;
      this.saved = saved;
      this.registered = groups;
      this.draft = saved.policy;
      this.reloadRequired = false;
    } catch (error) {
      if (this.controller.signal.aborted || this.handleAccessLoss?.(error)) return;
      this.message = this.groups ? 'Could not load tool exposure and registered groups.' : 'Could not load tool exposure.';
      this.reloadRequired = true;
    } finally {
      this.loading = false;
    }
  };

  change = (mode: ExposureMode, group?: string): void => {
    if (this.locked || (group !== undefined && !this.groups) || !this.modes.some(({ value }) => value === mode)) return;
    this.message = '';
    this.draft = group === undefined
      ? { ...this.draft, mode }
      : { ...this.draft, groups: { ...this.draft.groups, [group]: { mode } } };
  };

  add = (group: string): void => {
    if (!this.available.some(({ value }) => value === group)) return;
    this.change(this.draft.mode, group);
  };

  remove = (group: string): void => {
    if (this.locked || !this.groups) return;
    const groups = { ...this.draft.groups };
    delete groups[group];
    this.draft = { ...this.draft, groups };
    this.message = '';
  };

  reset = (): void => {
    if (this.locked || !this.canReset) return;
    this.draft = this.groups ? defaults : { ...this.draft, mode: defaults.mode };
    this.message = '';
  };

  save = async (): Promise<boolean> => {
    if (!this.canSave || !this.saved) return false;
    this.saving = true;
    this.message = '';
    try {
      this.saved = await this.adapter.save({
        operation: 'set_tool_exposure', expected_revision: this.saved.revision, policy: this.draft
      }, this.controller.signal);
      return !this.controller.signal.aborted;
    } catch (error) {
      if (!this.controller.signal.aborted && !this.handleAccessLoss?.(error)) this.reportFailure(error);
      return false;
    } finally {
      this.saving = false;
    }
  };

  private reportFailure(error: unknown): void {
    if (error instanceof ToolExposureConflictError) {
      this.reloadRequired = true;
      this.message = 'Tool exposure changed elsewhere. Reload the latest settings before editing again.';
    } else if (error instanceof ToolExposureRejectedError && error.code === 'direct_tools_required') {
      this.message = 'File upload tools require Direct mode for the default and every group.';
    } else if (error instanceof ToolExposureRejectedError && error.code === 'unknown_group') {
      this.message = this.groups
        ? 'A group is no longer registered. Remove its override or reload the registered groups.'
        : 'A group is no longer registered. Review group overrides in Permissions.';
    } else {
      this.message = 'Could not save tool exposure. Try again.';
    }
  }
}
