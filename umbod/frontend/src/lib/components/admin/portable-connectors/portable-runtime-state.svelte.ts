import { SvelteSet } from 'svelte/reactivity';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { invocationPolicyConflictResponseSchema, type InvocationPolicyMode } from '#lib/admin/invocation-policy.js';
import type { PortableConnectorRuntime } from '#lib/admin/portable-connectors/domain/schemas.js';
import type { PortableConnectors } from '#lib/admin/portable-connectors/port.js';
import { portableAccessFailure, portableDiagnosticMessage, portableEligibilityMessage, type PortableAccessFailure } from './portable-runtime-feedback.js';

type RuntimeApi = Pick<PortableConnectors, 'getRuntime' | 'setPublication' | 'setToolActivation' | 'setToolPolicy'>;
type RuntimeTool = PortableConnectorRuntime['tools'][number];
type RuntimeStatus = 'loading' | 'current' | 'failed' | 'unconfirmed' | PortableAccessFailure;
type RuntimeWrite = { kind: 'publication' } | { kind: 'activation' | 'policy'; name: string };

export class PortableRuntimeState {
  #runtime = $state.raw<PortableConnectorRuntime>();
  #status = $state<RuntimeStatus>('loading');
  #write = $state.raw<RuntimeWrite>();
  #error = $state<string>();
  #policyConflicts = new SvelteSet<string>();
  #request: AbortController | undefined;

  constructor(
    private readonly id: string,
    private readonly api: RuntimeApi,
    private readonly configurationSaving: () => boolean
  ) {}

  get status(): RuntimeStatus { return this.#status; }
  get error(): string | undefined { return this.#error; }
  get supportsConfigurationCheck(): boolean { return this.#status === 'current' && this.#runtime?.supported === true; }
  get writing(): boolean { return this.#write !== undefined; }
  get controlsDisabled(): boolean { return this.writing || this.configurationSaving(); }

  get publicationStatus(): 'Published' | 'Unpublished' | undefined {
    if (!this.#runtime) return undefined;
    return this.#runtime.published ? 'Published' : 'Unpublished';
  }

  get readiness(): string | undefined {
    if (!this.#runtime || this.#status !== 'current' || this.configurationSaving()) return undefined;
    return portableDiagnosticMessage(this.#runtime.diagnostic);
  }

  get publicationAction(): 'Publish' | 'Unpublish' | undefined {
    if (this.#status !== 'current' || !this.#runtime) return undefined;
    if (this.#runtime.published) return 'Unpublish';
    return this.#runtime.can_publish ? 'Publish' : undefined;
  }

  toolStatus(name: string): 'Enabled' | 'Disabled' | undefined {
    const tool = this.#tool(name);
    return tool && (tool.enabled ? 'Enabled' : 'Disabled');
  }

  toolAction(name: string): 'Enable' | 'Disable' | undefined {
    if (this.#status !== 'current') return undefined;
    const tool = this.#tool(name);
    if (!tool) return undefined;
    if (tool.enabled) return 'Disable';
    return tool.can_enable ? 'Enable' : undefined;
  }

  toolPolicyMode(name: string): InvocationPolicyMode | undefined {
    return this.#policyTool(name)?.invocation_mode;
  }

  hasPolicyConflict(name: string): boolean { return this.#policyConflicts.has(name); }

  isSavingPublication(): boolean { return this.#write?.kind === 'publication'; }

  isSavingTool(name: string): boolean { return this.#write?.kind === 'activation' && this.#write.name === name; }

  load = async (): Promise<void> => {
    if (this.writing) return;
    this.#request?.abort();
    const request = new AbortController();
    this.#request = request;
    this.#status = 'loading';
    this.#error = undefined;
    try {
      const runtime = await this.api.getRuntime(this.id, request.signal);
      if (!request.signal.aborted) {
        this.#policyConflicts.clear();
        this.#accept(runtime);
      }
    } catch (error) {
      if (request.signal.aborted) return;
      this.#runtime = undefined;
      this.#status = portableAccessFailure(error) ?? 'failed';
    } finally {
      if (this.#request === request) this.#request = undefined;
    }
  };

  changePublication = async (): Promise<void> => {
    const action = this.publicationAction;
    if (!action || this.controlsDisabled) return;
    await this.#mutate({ kind: 'publication' }, (signal) => this.api.setPublication(this.id, action === 'Publish', signal));
  };

  changeTool = async (name: string): Promise<void> => {
    const action = this.toolAction(name);
    if (!action || this.controlsDisabled) return;
    await this.#mutate({ kind: 'activation', name }, (signal) => this.api.setToolActivation(this.id, name, action === 'Enable', signal));
  };

  changeToolPolicy = async (name: string, mode: InvocationPolicyMode): Promise<void> => {
    const tool = this.#policyTool(name);
    if (!tool || tool.invocation_mode === mode || this.controlsDisabled) return;
    await this.#mutate({ kind: 'policy', name }, (signal) => this.api.setToolPolicy(this.id, name, mode, tool.policy_revision, signal));
  };

  dispose = (): void => {
    this.#request?.abort();
    this.#request = undefined;
  };

  #tool(name: string): RuntimeTool | undefined {
    return this.#runtime?.tools.find((item) => item.operation_name === name);
  }

  #policyTool(name: string): RuntimeTool | undefined {
    return this.#status === 'current' && this.#runtime?.supported ? this.#tool(name) : undefined;
  }

  #accept(runtime: PortableConnectorRuntime): void {
    this.#runtime = runtime;
    this.#status = 'current';
  }

  async #mutate(write: RuntimeWrite, save: (signal: AbortSignal) => Promise<PortableConnectorRuntime>): Promise<void> {
    const request = new AbortController();
    this.#request = request;
    this.#write = write;
    this.#error = undefined;
    try {
      const runtime = await save(request.signal);
      if (!request.signal.aborted) {
        if (write.kind === 'policy') this.#policyConflicts.delete(write.name);
        this.#accept(runtime);
      }
    } catch (error) {
      if (!request.signal.aborted) await this.#handleWriteFailure(write, error, request.signal);
    } finally {
      if (this.#request === request) {
        this.#request = undefined;
        this.#write = undefined;
      }
    }
  }

  async #handleWriteFailure(write: RuntimeWrite, error: unknown, signal: AbortSignal): Promise<void> {
    if (write.kind !== 'policy' || !this.#isPolicyConflict(write.name, error)) {
      this.#recordFailure(write, error);
      return;
    }
    try {
      const runtime = await this.api.getRuntime(this.id, signal);
      if (!signal.aborted) {
        this.#policyConflicts.add(write.name);
        this.#accept(runtime);
      }
    } catch (refreshError) {
      if (signal.aborted) return;
      const access = portableAccessFailure(refreshError);
      if (access) this.#runtime = undefined;
      this.#status = access ?? 'failed';
      this.#error = 'Could not reload the current invocation policy.';
    }
  }

  #isPolicyConflict(name: string, error: unknown): boolean {
    if (!(error instanceof HttpError) || error.status !== 409) return false;
    const conflict = invocationPolicyConflictResponseSchema.safeParse(error.body);
    return conflict.success && conflict.data.conflicts.some((tool) => tool.tool_id === name);
  }

  #recordFailure(write: RuntimeWrite, error: unknown): void {
    const access = portableAccessFailure(error);
    if (access) {
      this.#runtime = undefined;
      this.#status = access;
    } else if (error instanceof HttpError && error.status >= 400 && error.status < 500) {
      const fallback = {
        publication: 'Could not change publication.',
        activation: 'Could not change tool activation.',
        policy: 'Could not change invocation policy.'
      }[write.kind];
      this.#error = portableEligibilityMessage(error) ?? fallback;
      this.#status = 'failed';
    } else {
      this.#status = 'unconfirmed';
    }
  }
}
