import { SvelteMap } from 'svelte/reactivity';
import { mapResourceCatalog, type ResourceCatalog } from '#lib/admin/capability-catalogs.js';
import type { CapabilityPatch } from '#lib/admin/capability-contract.js';
import type { SdkInventory } from '#lib/admin/sdk-connectors/port.js';

type Activation = Extract<CapabilityPatch['operations'][number], { operation: 'set_capability_activation' }>;
type Kind = Exclude<Activation['capability_kind'], 'tool'>;
export type ReadSection = 'prompts' | 'resources';

function entries(inventory: SdkInventory): Map<string, boolean> {
  const values = new SvelteMap<string, boolean>();
  for (const prompt of inventory.prompts) values.set('prompt:' + prompt.name, prompt.activation_status === 'enabled');
  for (const item of inventory.resources) values.set(item.kind + ':' + item.uri, item.activation_status === 'enabled');
  return values;
}

export class SdkReadActivations {
  #inventory = $state.raw<SdkInventory>();
  #saved = $derived(this.#inventory && entries(this.#inventory));
  #changes = new SvelteMap<string, Activation>();

  get prompts(): SdkInventory['prompts'] { return this.#inventory?.prompts ?? []; }
  get resources(): ResourceCatalog { return mapResourceCatalog(this.#inventory?.resources ?? []); }

  rebase(inventory: SdkInventory): void {
    this.#inventory = inventory;
    for (const [id, change] of this.#changes) {
      const current = this.#saved?.get(id);
      if (current === undefined || current === (change.activation_status === 'enabled')) this.#changes.delete(id);
    }
  }

  enabled = (key: string, kind: Kind): boolean => {
    const id = kind + ':' + key;
    const change = this.#changes.get(id);
    return change ? change.activation_status === 'enabled' : this.#saved?.get(id) === true;
  };

  set = (key: string, kind: Kind, enabled: boolean): void => {
    const id = kind + ':' + key;
    const saved = this.#saved?.get(id);
    if (saved === undefined) return;
    if (enabled === saved) this.#changes.delete(id);
    else this.#changes.set(id, {
      operation: 'set_capability_activation', capability_kind: kind, capability_key: key,
      activation_status: enabled ? 'enabled' : 'disabled'
    });
  };

  changes(section: ReadSection): Activation[] {
    return [...this.#changes.values()].filter((item) => (item.capability_kind === 'prompt') === (section === 'prompts'));
  }

  acknowledges(response: SdkInventory, changes: readonly Activation[]): boolean {
    const values = entries(response);
    return response.tools_status === 'available' && changes.every((change) =>
      values.get(change.capability_kind + ':' + change.capability_key) === (change.activation_status === 'enabled'));
  }
}
