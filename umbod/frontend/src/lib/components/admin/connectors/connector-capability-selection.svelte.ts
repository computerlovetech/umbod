import { connectorCapabilities, type ConnectorCapability } from '#lib/admin/connector-capabilities.js';

export class ConnectorCapabilitySelection {
  #active: ConnectorCapability;

  constructor(initial: ConnectorCapability) {
    this.#active = $state(initial);
  }

  get active(): ConnectorCapability { return this.#active; }

  select = (capability: ConnectorCapability): void => { this.#active = capability; };

  move = (key: string): ConnectorCapability | undefined => {
    const current = connectorCapabilities.indexOf(this.#active);
    const count = connectorCapabilities.length;
    const index = key === 'Home' ? 0 : key === 'End' ? count - 1 :
      key === 'ArrowLeft' ? (current + count - 1) % count :
      key === 'ArrowRight' ? (current + 1) % count : undefined;
    if (index === undefined) return undefined;
    const capability = connectorCapabilities[index];
    if (capability) this.select(capability);
    return capability;
  };
}
