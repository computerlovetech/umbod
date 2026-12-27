import type { Capabilities } from '#lib/admin/capability-contract.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { acknowledgesToolSettings, decodeInvocationPolicyConflicts } from '#lib/admin/tool-activation-reconciliation.js';
import type { SdkConnectorRuntime, SdkRuntimeDiagnostic } from '#lib/admin/sdk-connectors/domain/schemas.js';
import type { SdkConfigurationState } from './sdk-configuration-state.svelte.js';
import { sdkRow } from '#lib/admin/unified-connectors.js';
import { SdkReadActivations, type ReadSection } from './sdk-read-activations.svelte.js';
import { sdkSections, type SdkConnectors, type SdkInventory } from '#lib/admin/sdk-connectors/port.js';
import { sdkAccessFailure, sdkEligibilityMessage, type SdkAccessFailure } from './sdk-runtime-feedback.js';
import { SdkToolSettingsDraft } from './sdk-tool-settings-draft.svelte.js';

type RuntimeApi = Pick<SdkConnectors, 'inventory' | 'getRuntime' | 'publication' | 'capabilities'>;
type RuntimeStatus = 'loading' | 'current' | 'failed' | 'unconfirmed' | SdkAccessFailure;
type RuntimeWrite = 'publication' | 'tools' | ReadSection;

export class SdkRuntimeState {
  #runtime = $state.raw<SdkConnectorRuntime>();
  #status = $state<RuntimeStatus>('loading');
  #write = $state<RuntimeWrite>();
  #error = $state<string>();
  #request: AbortController | undefined;
  #confirmedPolicies = new Map<string, Capabilities<'tools'>['tools'][number]>();

  readonly reads = new SdkReadActivations();

  get canEditReads(): boolean { return this.#status === 'current' && this.#runtime?.supported === true; }

  saveReads = async (section: ReadSection): Promise<void> => {
    const operations = this.reads.changes(section);
    if (!operations.length || !this.canEditReads || this.controlsDisabled) return;
    await this.#mutate(section, async (signal) => {
      const response = await this.api.capabilities.patch('sdk', this.id, { operations }, sdkSections, signal);
      if (signal.aborted) return;
      if (response.connector_kind !== 'sdk' || response.connector_id !== this.id || !this.reads.acknowledges(response, operations)) {
        this.#status = 'unconfirmed';
        return;
      }
      this.reads.rebase(response);
      await this.#refreshAfterWrite(signal, 'Changes saved, but could not reload the runtime state.');
    });
  };

  readonly toolSettings = new SdkToolSettingsDraft(
    () => this.#status === 'current' ? this.#runtime : undefined,
    () => this.controlsDisabled
  );

  constructor(
    private readonly id: string,
    private readonly api: RuntimeApi,
    private readonly configuration: SdkConfigurationState,
    private readonly localBusy: () => boolean,
    private readonly onWriteStart: () => void,
    private readonly onWriteSettled: () => void
  ) {}

  get status(): RuntimeStatus { return this.#status; }
  get error(): string | undefined { return this.#error; }
  get accessLost(): boolean { return this.#status === 'expired' || this.#status === 'denied'; }
  get supportsConfigurationCheck(): boolean {
    const diagnostic = this.#status === 'current' ? this.#runtime?.diagnostic : undefined;
    return diagnostic !== 'unsupported_deployment' && diagnostic !== 'unsupported_inventory';
  }
  get writing(): boolean { return this.#write !== undefined; }
  get savingTools(): boolean { return this.#write === 'tools'; }
  get controlsDisabled(): boolean { return this.writing || this.localBusy(); }

  get ready(): boolean | undefined {
    return this.#status === 'current' ? this.#runtime?.ready : undefined;
  }

  get readiness(): SdkRuntimeDiagnostic | undefined {
    if (!this.#runtime || this.#status !== 'current' || this.localBusy()) return undefined;
    return this.#runtime.diagnostic;
  }

  get publicationAction(): 'Publish' | 'Unpublish' | undefined {
    if (this.#status !== 'current' || !this.#runtime) return undefined;
    const actions = this.configuration.connector.availableActions;
    if (this.#runtime.published) return actions.includes('unpublish') ? 'Unpublish' : undefined;
    return this.#runtime.can_publish && actions.includes('publish') ? 'Publish' : undefined;
  }

  isSavingPublication(): boolean { return this.#write === 'publication'; }

  load = (): Promise<void> => this.#load('initial');

  async #load(mode: 'initial' | 'refresh'): Promise<void> {
    if (this.#request) return;
    const request = new AbortController();
    this.#request = request;
    this.#status = 'loading';
    this.#error = undefined;
    try {
      const runtime = mode === 'initial'
        ? await this.api.getRuntime(this.id, request.signal)
        : await this.#readCurrent(request.signal);
      if (!request.signal.aborted) this.#accept(runtime);
    } catch (error) {
      if (request.signal.aborted) return;
      this.#runtime = undefined;
      this.#status = sdkAccessFailure(error) ?? 'failed';
    } finally {
      if (this.#request === request) this.#request = undefined;
    }
  }

  async #readCurrent(signal: AbortSignal): Promise<SdkConnectorRuntime> {
    const [runtime, summary] = await Promise.allSettled([
      this.api.getRuntime(this.id, signal), this.api.inventory.get('sdk', this.id, signal)
    ]);
    if (summary.status === 'rejected') {
      if (!signal.aborted) this.configuration.updateConnector({ ...this.configuration.connector, availableActions: [] });
      throw summary.reason;
    }
    if (!signal.aborted) this.configuration.updateConnector(sdkRow(summary.value));
    if (runtime.status === 'rejected') throw runtime.reason;
    return runtime.value;
  }

  async refresh(): Promise<boolean> {
    if (this.writing) return false;
    this.dispose();
    await this.#load('refresh');
    return this.status === 'current';
  }

  changePublication = async (): Promise<void> => {
    const action = this.publicationAction;
    if (!action || this.controlsDisabled) return;
    await this.#mutate('publication', async (signal) => {
      await this.api.publication.change('sdk', this.id, action === 'Publish' ? 'publish' : 'unpublish', signal);
      if (!signal.aborted) await this.#refreshAfterWrite(signal, 'Could not reload the current publication status.');
    });
  };

  saveTools = async (): Promise<void> => {
    if (!this.toolSettings.canSave) return;
    const changes = this.toolSettings.request;
    await this.#mutate('tools', async (signal) => {
      let response: SdkInventory;
      try {
        response = await this.api.capabilities.patch('sdk', this.id, changes, sdkSections, signal);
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
      this.reads.rebase(response);
      for (const tool of response.tools) this.#confirmedPolicies.set(tool.name, tool);
      await this.#refreshAfterWrite(signal, 'Tool changes saved, but could not reload the runtime state.');
    });
  };

  dispose = (): void => {
    this.#request?.abort();
    this.#request = undefined;
  };

  #accept(runtime: SdkConnectorRuntime): void {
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
      const runtime = await this.#readCurrent(signal);
      if (signal.aborted) return false;
      this.#accept(runtime);
      return true;
    } catch (error) {
      if (signal.aborted) return false;
      const access = sdkAccessFailure(error);
      this.#runtime = undefined;
      this.#status = access ?? 'failed';
      this.#error = failureMessage;
      return false;
    }
  }

  #recordFailure(write: RuntimeWrite, error: unknown): void {
    const access = sdkAccessFailure(error);
    if (access) {
      this.#runtime = undefined;
      this.#status = access;
    } else if (error instanceof HttpError && error.status >= 400 && error.status < 500) {
      this.#error = sdkEligibilityMessage(error) ?? (write === 'publication' ? 'Could not change publication.' : write === 'tools' ? 'Could not save tool changes.' : `Could not save ${write}.`);
      this.#status = 'failed';
    } else {
      this.#status = 'unconfirmed';
    }
  }
}
