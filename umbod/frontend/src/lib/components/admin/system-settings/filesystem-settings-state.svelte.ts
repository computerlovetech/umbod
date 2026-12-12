import type { FilesystemSettings, FilesystemSettingsPatch } from '#lib/admin/system-settings/domain/filesystem-settings.js';
import type { FilesystemSettingsAdministration } from '#lib/admin/system-settings/filesystem-settings-port.js';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';

type Approval = Readonly<FilesystemSettings['require_mcp_file_deletion_approval']>;
type ApprovalDraft = FilesystemSettingsPatch['require_mcp_file_deletion_approval'];
type Operation = 'read' | 'write';
type Failure = { kind: Operation | 'access' | 'unavailable'; message: string };

const sourceLabels: Record<Approval['source'], string> = {
  admin_override: 'Admin override',
  deployment_default: 'Deployment default',
  built_in_default: 'Built-in default'
};

class FilesystemSetting<Saved, Draft> {
  #saved = $state.raw<Saved | null>(null);
  #draft = $state.raw<Draft | null>(null);
  #failure = $state.raw<Failure | null>(null);
  #pending = $state.raw<{ controller: AbortController; operation: Operation } | null>(null);

  constructor(
    private readonly read: (signal: AbortSignal) => Promise<Saved>,
    private readonly write: (draft: Draft, signal: AbortSignal) => Promise<Saved>,
    private readonly messages: Record<Operation, string> & { unavailable?: string }
  ) {}

  get saved(): Saved | null { return this.#saved; }
  get draft(): Draft | null { return this.#draft; }
  get loading(): boolean { return this.#saved === null && this.#failure === null; }
  get saving(): boolean { return this.#pending?.operation === 'write'; }
  get canRetry(): boolean { return this.#failure?.kind === 'read'; }
  get failure(): Failure | null { return this.#failure; }

  load(): Promise<void> | undefined {
    if (this.#pending || this.#saved !== null || this.#failure?.kind === 'access' || this.#failure?.kind === 'unavailable') return;
    return this.#request(this.read, 'read');
  }

  change(draft: Draft | null): void {
    if (this.#saved === null || this.#pending) return;
    this.#draft = draft;
    this.#failure = null;
  }

  save(): Promise<void> | undefined {
    const draft = this.#draft;
    if (this.#pending || draft === null) return;
    return this.#request((signal): Promise<Saved> => this.write(draft, signal), 'write');
  }

  discard(): void {
    if (this.#pending) return;
    if (this.#failure?.kind !== 'write') {
      this.change(null);
      return;
    }
    this.#saved = null;
    this.#draft = null;
    void this.load();
  }

  dispose(): void {
    this.#pending?.controller.abort();
    this.#pending = null;
  }

  async #request(send: (signal: AbortSignal) => Promise<Saved>, operation: Operation): Promise<void> {
    const controller = new AbortController();
    this.#pending = { controller, operation };
    this.#failure = null;
    try {
      const saved = await send(controller.signal);
      if (controller.signal.aborted) return;
      this.#saved = saved;
      this.#draft = null;
    } catch (error) {
      if (!controller.signal.aborted) this.#recordFailure(error, operation);
    } finally {
      if (!controller.signal.aborted) this.#pending = null;
    }
  }

  #recordFailure(error: unknown, operation: Operation): void {
    if (error instanceof AuthenticationRequiredError || (error instanceof HttpError && error.status === 403)) {
      this.#saved = null;
      this.#draft = null;
      this.#failure = {
        kind: 'access',
        message: error instanceof AuthenticationRequiredError
          ? 'Sign in again to access system settings.'
          : 'You do not have permission to access system settings.'
      };
      return;
    }
    if (error instanceof HttpError && error.status === 409 && this.messages.unavailable) {
      this.#saved = null;
      this.#draft = null;
      this.#failure = { kind: 'unavailable', message: this.messages.unavailable };
      return;
    }
    this.#failure = { kind: operation, message: this.messages[operation] };
  }
}

export class FilesystemSettingsState {
  readonly #approval: FilesystemSetting<Approval, ApprovalDraft>;
  readonly #mcp: FilesystemSetting<boolean, boolean>;

  constructor(settings: FilesystemSettingsAdministration) {
    this.#approval = new FilesystemSetting(
      async (signal): Promise<Approval> => (await settings.get(signal)).require_mcp_file_deletion_approval,
      async (draft, signal): Promise<Approval> => (await settings.update({ require_mcp_file_deletion_approval: draft }, signal)).require_mcp_file_deletion_approval,
      { read: 'Could not load filesystem settings.', write: 'Could not confirm that your changes were saved. Try again.' }
    );
    this.#mcp = new FilesystemSetting(
      async (signal): Promise<boolean> => (await settings.getMcp(signal)).enabled,
      async (enabled, signal): Promise<boolean> => (await settings.updateMcp({ enabled }, signal)).enabled,
      {
        read: 'Could not load filesystem access over MCP.',
        write: 'Could not confirm that filesystem access over MCP was saved. Try again.',
        unavailable: 'Changing filesystem access over MCP requires shared persistent storage.'
      }
    );
  }

  get approvalReady(): boolean { return !this.#accessFailure && this.#approval.saved !== null; }
  get mcpReady(): boolean { return !this.#accessFailure && this.#mcp.saved !== null; }
  get busy(): boolean { return this.#approval.saving || this.#mcp.saving; }
  get loading(): boolean { return !this.#accessFailure && (this.#approval.loading || this.#mcp.loading); }
  get dirty(): boolean { return !this.#accessFailure && (this.#approval.draft !== null || this.#mcp.draft !== null); }
  get resetting(): boolean { return this.#approval.draft?.operation === 'reset'; }
  get checked(): boolean { return this.#approval.draft?.operation === 'set' ? this.#approval.draft.value : (this.#approval.saved?.value ?? false); }
  get mcpEnabled(): boolean { return this.#mcp.draft ?? this.#mcp.saved ?? false; }
  get canReset(): boolean { return this.#approval.saved?.source === 'admin_override' && !this.resetting; }
  get sourceLabel(): string { return this.#approval.saved ? sourceLabels[this.#approval.saved.source] : ''; }
  get canRetry(): boolean { return !this.#accessFailure && (this.#approval.canRetry || this.#mcp.canRetry); }
  get canNavigateToProtectedSettings(): boolean { return !this.#approval.loading && !this.#accessFailure; }

  get failures(): readonly string[] {
    if (this.#accessFailure) return [this.#accessFailure.message];
    return [this.#mcp.failure, this.#approval.failure].flatMap((failure): string[] => failure ? [failure.message] : []);
  }

  get #accessFailure(): Failure | undefined {
    return [this.#approval.failure, this.#mcp.failure].find((failure): failure is Failure => failure?.kind === 'access');
  }

  load = async (): Promise<void> => {
    if (this.#accessFailure) return;
    await Promise.all([this.#approval.load(), this.#mcp.load()]);
  };

  change = (value: boolean): void => {
    if (this.busy || this.resetting || !this.approvalReady) return;
    this.#approval.change(value === this.#approval.saved?.value ? null : { operation: 'set', value });
  };

  changeMcp = (enabled: boolean): void => {
    if (this.busy || !this.mcpReady) return;
    this.#mcp.change(enabled === this.#mcp.saved ? null : enabled);
  };

  reset = (): void => {
    if (this.busy || !this.approvalReady || !this.canReset) return;
    this.#approval.change({ operation: 'reset' });
  };

  discard = (): void => {
    if (this.busy || this.#accessFailure) return;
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
