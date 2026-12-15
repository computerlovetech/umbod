import type { Capabilities } from '#lib/admin/capability-contract.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { acknowledgesToolSettings, decodeInvocationPolicyConflicts } from '#lib/admin/tool-activation-reconciliation.js';
import type { PortableConnectorRuntime, PortableRuntimeDiagnostic } from '#lib/admin/portable-connectors/domain/schemas.js';
import type { PortableConnectors } from '#lib/admin/portable-connectors/port.js';
import { portableAccessFailure, portableEligibilityMessage, type PortableAccessFailure } from './portable-runtime-feedback.js';
import { PortableToolSettingsDraft } from './portable-tool-settings-draft.svelte.js';

type RuntimeApi = Pick<PortableConnectors, 'getRuntime' | 'publication' | 'capabilities'>;
type RuntimeStatus = 'loading' | 'current' | 'failed' | 'unconfirmed' | PortableAccessFailure;
type RuntimeWrite = 'publication' | 'tools';

export class PortableRuntimeState {
  #runtime = $state.raw<PortableConnectorRuntime>();
  #status = $state<RuntimeStatus>('loading');
  #write = $state<RuntimeWrite>();
  #error = $state<string>();
  #request: AbortController | undefined;
  #confirmedPolicies = new Map<string, Capabilities<'tools'>['tools'][number]>();

  readonly toolSettings = new PortableToolSettingsDraft(
    () => this.#status === 'current' ? this.#runtime : undefined,
    () => this.controlsDisabled
  );

  constructor(
    private readonly id: string,
    private readonly api: RuntimeApi,
    private readonly localBusy: () => boolean,
    private readonly onWriteStart: () => void,
    private readonly onWriteSettled: () => void
  ) {}

  get status(): RuntimeStatus { return this.#status; }
  get error(): string | undefined { return this.#error; }
  get requiresConfigurationCheck(): boolean {
    const diagnostic = this.#status === 'current' ? this.#runtime?.diagnostic : undefined;
    return diagnostic !== 'unsupported_deployment' && diagnostic !== 'unsupported_inventory';
  }
  get writing(): boolean { return this.#write !== undefined; }
  get savingTools(): boolean { return this.#write === 'tools'; }
  get controlsDisabled(): boolean { return this.writing || this.localBusy(); }

  get publicationStatus(): 'Published' | 'Unpublished' | undefined {
    if (!this.#runtime) return undefined;
    return this.#runtime.published ? 'Published' : 'Unpublished';
  }

  get readiness(): PortableRuntimeDiagnostic | undefined {
    if (!this.#runtime || this.#status !== 'current' || this.localBusy()) return undefined;
    return this.#runtime.diagnostic;
  }

  get publicationAction(): 'Publish' | 'Unpublish' | undefined {
    if (this.#status !== 'current' || !this.#runtime) return undefined;
    if (this.#runtime.published) return 'Unpublish';
    return this.#runtime.can_publish ? 'Publish' : undefined;
  }

  isSavingPublication(): boolean { return this.#write === 'publication'; }

  load = async (): Promise<void> => {
    if (this.#request) return;
    const request = new AbortController();
    this.#request = request;
    this.#status = 'loading';
    this.#error = undefined;
    try {
      const runtime = await this.api.getRuntime(this.id, request.signal);
      if (!request.signal.aborted) this.#accept(runtime);
    } catch (error) {
      if (request.signal.aborted) return;
      this.#runtime = undefined;
      this.#status = portableAccessFailure(error) ?? 'failed';
    } finally {
      if (this.#request === request) this.#request = undefined;
    }
  };

  async refresh(): Promise<boolean> {
    if (this.writing) return false;
    this.dispose();
    await this.load();
    return this.status === 'current';
  }

  changePublication = async (): Promise<void> => {
    const action = this.publicationAction;
    if (!action || this.controlsDisabled) return;
    await this.#mutate('publication', async (signal) => {
      await this.api.publication.change('portable', this.id, action === 'Publish' ? 'publish' : 'unpublish', signal);
      if (!signal.aborted) await this.#refreshAfterWrite(signal, 'Could not reload the current publication status.');
    });
  };

  saveTools = async (): Promise<void> => {
    if (!this.toolSettings.canSave) return;
    const changes = this.toolSettings.request;
    await this.#mutate('tools', async (signal) => {
      let response: Capabilities<'tools'>;
      try {
        response = await this.api.capabilities.patch('portable', this.id, changes, ['tools'], signal);
      } catch (error) {
        if (signal.aborted) return;
        const conflicts = decodeInvocationPolicyConflicts(error)?.filter(({ tool_id }) =>
          changes.operations.some((op) => op.operation === 'set_capability_invocation_policy' && op.capability_key === tool_id)
        );
        if (!conflicts?.length) throw error;
        if (await this.#refreshAfterWrite(signal, 'Could not reload the current invocation policy.') && !signal.aborted) {
          this.toolSettings.recordConflicts(conflicts);
        }
        return;
      }
      if (signal.aborted) return;
      if (!acknowledgesToolSettings(this.id, changes, response)) {
        this.#status = 'unconfirmed';
        return;
      }
      this.toolSettings.accept(response);
      for (const tool of response.tools) this.#confirmedPolicies.set(tool.name, tool);
      await this.#refreshAfterWrite(signal, 'Tool changes saved, but could not reload the runtime state.');
    });
  };

  dispose = (): void => {
    this.#request?.abort();
    this.#request = undefined;
  };

  #accept(runtime: PortableConnectorRuntime): void {
    if (runtime.supported && runtime.tools.some((tool) => {
      const confirmed = this.#confirmedPolicies.get(tool.operation_name);
      return confirmed && (tool.policy_revision < confirmed.policy_revision ||
        (tool.policy_revision === confirmed.policy_revision && tool.invocation_mode !== confirmed.invocation_mode));
    })) throw new Error('Runtime lookup is older than the confirmed tool settings.');
    this.toolSettings.rebase(runtime);
    this.#runtime = runtime;
    this.#status = 'current';
  }

  async #mutate(write: RuntimeWrite, save: (signal: AbortSignal) => Promise<void>): Promise<void> {
    this.#request?.abort();
    const request = new AbortController();
    this.#request = request;
    this.#write = write;
    this.#error = undefined;
    this.onWriteStart();
    try {
      await save(request.signal);
    } catch (error) {
      if (!request.signal.aborted) this.#recordFailure(write, error);
    } finally {
      if (this.#request === request) {
        this.#request = undefined;
        this.#write = undefined;
        this.onWriteSettled();
      }
    }
  }

  async #refreshAfterWrite(signal: AbortSignal, failureMessage: string): Promise<boolean> {
    try {
      const runtime = await this.api.getRuntime(this.id, signal);
      if (signal.aborted) return false;
      this.#accept(runtime);
      return true;
    } catch (error) {
      if (signal.aborted) return false;
      const access = portableAccessFailure(error);
      this.#runtime = undefined;
      this.#status = access ?? 'failed';
      this.#error = failureMessage;
      return false;
    }
  }

  #recordFailure(write: RuntimeWrite, error: unknown): void {
    const access = portableAccessFailure(error);
    if (access) {
      this.#runtime = undefined;
      this.#status = access;
    } else if (error instanceof HttpError && error.status >= 400 && error.status < 500) {
      this.#error = portableEligibilityMessage(error) ?? (write === 'publication' ? 'Could not change publication.' : 'Could not save tool changes.');
      this.#status = 'failed';
    } else {
      this.#status = 'unconfirmed';
    }
  }
}
