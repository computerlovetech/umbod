import type { ActivationStatuses } from '#lib/admin/capability-views.js';
import type { CapabilityActivationStatus, PromptCatalog } from '#lib/admin/capability-catalogs.js';

export class DownstreamMcpPromptCatalogState {
  prompts: PromptCatalog['prompts'];
  persistedStatuses: Record<string, CapabilityActivationStatus>;
  pending = $state(false);
  changedPrompts = $derived.by(() =>
    this.prompts
      .filter((prompt) => this.persistedStatuses[prompt.name] !== prompt.activation_status)
      .map((prompt) => ({ promptId: prompt.name, activationStatus: prompt.activation_status }))
  );
  dirty = $derived(this.changedPrompts.length > 0);
  catalog = $derived.by((): PromptCatalog => ({
    prompts: this.prompts
  }));

  constructor(catalog: PromptCatalog) {
    this.prompts = $state(catalog.prompts);
    this.persistedStatuses = $state(Object.fromEntries(catalog.prompts.map((prompt) => [prompt.name, prompt.activation_status])));
  }

  setPromptActivation = (name: string, enabled: boolean): void => {
    if (this.pending) return;
    const activationStatus: CapabilityActivationStatus = enabled ? 'enabled' : 'disabled';
    this.prompts = this.prompts.map((prompt) =>
      prompt.name === name ? { ...prompt, activation_status: activationStatus } : prompt
    );
  };

  activationEnabled = (name: string): boolean =>
    (this.prompts.find((prompt) => prompt.name === name)?.activation_status ?? 'disabled') === 'enabled';

  beginSave = (): void => {
    this.pending = true;
  };

  finishSave = (activations?: ActivationStatuses): void => {
    if (activations) {
      this.persistedStatuses = activations;
      this.prompts = this.prompts.map((prompt) => ({
        ...prompt, activation_status: activations[prompt.name] ?? prompt.activation_status
      }));
    }
    this.pending = false;
  };

  reconcileAuthoritative = (activations: ActivationStatuses): void => {
    this.persistedStatuses = activations;
  };

  activationRequestJson = (): string => JSON.stringify(this.changedPrompts);
}
