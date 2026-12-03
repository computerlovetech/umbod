import { getContext, setContext, type Snippet } from 'svelte';
import type { UnifiedConnectorKind, UnifiedConnectorRow } from '#lib/admin/unified-connectors.js';

export type ConnectorWorkspaceSidebar = Readonly<{
  kind: UnifiedConnectorKind;
  items: readonly UnifiedConnectorRow[];
  selectedId: string | undefined;
  detailLabel: string;
  onselect: (connectorId: string) => void;
  actions: Snippet<[string]>;
}>;

const sidebarContext = Symbol('connector workspace sidebar');

export class ConnectorWorkspaceSidebarState {
  #registration = $state.raw<Readonly<{ inventory: readonly UnifiedConnectorRow[]; sidebar: ConnectorWorkspaceSidebar }>>();

  forInventory(inventory: readonly UnifiedConnectorRow[]): ConnectorWorkspaceSidebar | undefined {
    const registration = this.#registration;
    return registration?.inventory === inventory ? registration.sidebar : undefined;
  }

  register(inventory: readonly UnifiedConnectorRow[], sidebar: ConnectorWorkspaceSidebar): () => void {
    const registration = { inventory, sidebar };
    this.#registration = registration;
    return () => {
      if (this.#registration === registration) this.#registration = undefined;
    };
  }
}

export function provideConnectorWorkspaceSidebar(): ConnectorWorkspaceSidebarState {
  return setContext(sidebarContext, new ConnectorWorkspaceSidebarState());
}

export function getConnectorWorkspaceSidebar(): ConnectorWorkspaceSidebarState | undefined {
  return getContext(sidebarContext);
}
