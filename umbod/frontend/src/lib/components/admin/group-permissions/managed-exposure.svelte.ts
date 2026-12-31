import { SvelteMap } from 'svelte/reactivity';
import type { ExposureOperation, ExposureOverride, PermissionTarget, PermissionTargets, TargetExposureView } from '#lib/admin/permission-targets.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { modeLabels } from '../tool-exposure/tool-exposure-state.svelte';
import { ExposureEditor, type ExposureRow } from './exposure-editor.svelte';
import { matchesSnapshot } from './permission-presentation.js';
import type { SourceLabel } from './target-pickers.js';

function effectiveLabel(operations: readonly ExposureOperation[]): string {
  const first = operations[0];
  if (!first) return 'Unavailable';
  return operations.every((item) => item.mode === first.mode) ? modeLabels[first.mode] : 'Varies by tool';
}

export class ManagedExposure extends ExposureEditor<string> {
  readonly scope = 'managed';
  private readonly controller = new AbortController();
  private snapshot = $state.raw<TargetExposureView>();
  private gate = $state(false);
  loading = $state(false);
  ready = $derived(!!this.snapshot);
  gated = $derived(this.snapshot?.requires_opt_in === true);
  editable = $derived(this.snapshot?.can_edit === true);
  canEdit = $derived(this.editable && !this.loading && !this.saving && !this.message);
  dirty = $derived(!!this.snapshot && (this.gate !== this.snapshot.enabled || this.drafts.size > 0));
  canSave = $derived(this.canEdit && this.dirty);
  targets = $derived.by((): ExposureRow[] => {
    if (!this.snapshot) return [];
    const saved = new SvelteMap(this.snapshot.overrides.map((item) => [item.provider_key, item.mode]));
    return this.snapshot.providers.map((provider): ExposureRow => ({
      id: provider.provider_key,
      name: provider.display_name || provider.provider_key,
      icon: { kind: 'connector', url: undefined },
      defaultMode: provider.default_mode,
      directOnly: provider.direct_only,
      evidence: {
        available: provider.available, operations: provider.operations,
        effective: effectiveLabel(provider.operations), label: this.label
      },
      ...this.choice(provider.provider_key, saved.get(provider.provider_key) ?? 'inherit')
    }));
  });
  overrides = $derived(this.targets.filter((row) => row.mode !== 'inherit'));

  constructor(
    private readonly target: PermissionTarget,
    private readonly label: SourceLabel,
    private readonly api: Pick<PermissionTargets, 'toolExposure' | 'replaceToolExposure'>,
    private readonly requiresOptIn: boolean
  ) {
    super();
  }

  get enabled(): boolean { return this.gate; }

  setEnabled = (enabled: boolean): void => {
    if (this.canEdit && this.gated) this.gate = enabled;
  };

  private accept(view: TargetExposureView): void {
    if (this.controller.signal.aborted) return;
    if (!matchesSnapshot(view, this.target, this.requiresOptIn)) {
      this.message = 'This permission target is unavailable.';
      return;
    }
    this.snapshot = view;
    this.gate = view.enabled;
    this.drafts.clear();
    this.message = '';
  }

  reload = async (): Promise<void> => {
    if (this.controller.signal.aborted || this.loading || this.saving || (this.ready && !this.message)) return;
    this.loading = true;
    try {
      this.accept(await this.api.toolExposure(this.target));
    } catch (error) {
      if (this.controller.signal.aborted) return;
      this.message = error instanceof HttpError && error.status === 409
        ? 'Check memberships before editing tool exposure.' : 'Could not load tool exposure.';
    } finally {
      this.loading = false;
    }
  };

  discard = (): void => {
    if (!this.snapshot || this.saving || this.loading) return;
    this.gate = this.snapshot.enabled;
    this.drafts.clear();
  };

  save = async (): Promise<void> => {
    if (this.controller.signal.aborted || !this.canSave || !this.snapshot) return;
    this.saving = true;
    try {
      this.accept(await this.api.replaceToolExposure(this.target, {
        expected_etag: this.snapshot.etag, enabled: this.gate,
        overrides: this.targets.flatMap((row): ExposureOverride[] =>
          row.mode === 'inherit' ? [] : [{ provider_key: row.id, mode: row.mode }]
        )
      }));
    } catch (error) {
      if (this.controller.signal.aborted) return;
      this.message = error instanceof HttpError && error.status === 409
        ? 'Tool exposure or permissions changed. Reload to discard this draft and review current settings.'
        : 'Could not confirm the save. Reload to discard this draft and check the saved settings.';
    } finally {
      this.saving = false;
    }
  };

  dispose = (): void => this.controller.abort();
}
