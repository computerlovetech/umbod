import type { BooleanSetting } from '#lib/admin/system-settings/domain/boolean-setting.js';
import type { FilesystemSettingsAdministration } from '#lib/admin/system-settings/boolean-setting-port.js';
import { BooleanSettingState } from './boolean-setting-state.svelte';

const sourceLabels: Record<BooleanSetting['source'], string> = {
  admin_override: 'Admin override',
  deployment_default: 'Deployment default',
  built_in_default: 'Built-in default'
};

export class FilesystemSettingsState {
  readonly #approval: BooleanSettingState;
  readonly #mcp: BooleanSettingState;

  constructor(settings: FilesystemSettingsAdministration) {
    this.#approval = new BooleanSettingState(settings.approval, {
      read: 'Could not load filesystem settings.',
      write: 'Could not confirm that your changes were saved. Try again.',
      conflict: 'Deletion approval changed. Reload and make your change again.'
    });
    this.#mcp = new BooleanSettingState(settings.mcp, {
      read: 'Could not load filesystem access over MCP.',
      write: 'Could not confirm that filesystem access over MCP was saved. Try again.',
      unavailable: 'Changing filesystem access over MCP requires shared persistent storage.',
      conflict: 'Filesystem access over MCP changed. Reload and make your change again.'
    });
  }

  get approvalReady(): boolean { return this.#allowed && this.#approval.ready; }
  get mcpReady(): boolean { return this.#allowed && this.#mcp.ready; }
  get busy(): boolean { return this.#approval.saving || this.#mcp.saving; }
  get loading(): boolean { return this.#allowed && (this.#approval.loading || this.#mcp.loading); }
  get dirty(): boolean { return this.#allowed && (this.#approval.dirty || this.#mcp.dirty); }
  get resetting(): boolean { return this.#approval.resetting; }
  get checked(): boolean { return this.#approval.checked; }
  get mcpEnabled(): boolean { return this.#mcp.checked; }
  get canChange(): boolean { return this.#allowed && !this.busy && this.#approval.canSet; }
  get canChangeMcp(): boolean { return this.#allowed && !this.busy && this.#mcp.canSet; }
  get canReset(): boolean { return this.#approval.canReset; }
  get sourceLabel(): string { return this.#approval.saved ? sourceLabels[this.#approval.saved.source] : ''; }
  get canRetry(): boolean { return this.#allowed && (this.#approval.canRetry || this.#mcp.canRetry); }
  get conflicted(): boolean { return this.#approval.conflicted || this.#mcp.conflicted; }
  get canNavigateToProtectedSettings(): boolean { return !this.#approval.loading && this.#allowed; }

  get failures(): readonly string[] {
    const controls = [this.#mcp, this.#approval];
    const denied = controls.find((control) => !control.allowed);
    if (denied?.failure) return [denied.failure];
    return controls.flatMap((control): string[] => control.failure ? [control.failure] : []);
  }

  get #allowed(): boolean { return this.#approval.allowed && this.#mcp.allowed; }

  load = async (): Promise<void> => {
    if (!this.#allowed) return;
    await Promise.all([this.#approval.load(), this.#mcp.load()]);
  };

  change = (value: boolean): void => {
    if (this.canChange) this.#approval.change(value);
  };

  changeMcp = (enabled: boolean): void => {
    if (this.canChangeMcp) this.#mcp.change(enabled);
  };

  reset = (): void => {
    if (!this.busy && this.#allowed) this.#approval.reset();
  };

  discard = (): void => {
    if (this.busy || !this.#allowed) return;
    this.#approval.discard();
    this.#mcp.discard();
  };

  save = async (): Promise<void> => {
    if (this.busy || !this.dirty) return;
    await Promise.all([this.#approval.save(), this.#mcp.save()]);
  };

  dispose = (): void => {
    this.#approval.dispose();
    this.#mcp.dispose();
  };
}
