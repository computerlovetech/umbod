import { createContext } from 'svelte';

import { isSdkRow, type SdkConnectorRow, type UnifiedConnectorKind, type UnifiedConnectorRow } from '#lib/admin/unified-connectors.js';

type ConnectorSetupEntry = {
  disabled: () => boolean;
} & (
  | { kind: 'mcp'; create: (trigger: HTMLButtonElement, setupId?: string) => void }
  | { kind: 'sdk'; selectedConnectorId: string | undefined; items: () => readonly SdkConnectorRow[]; configureSelected: () => boolean }
);

export const [getAddConnector, provideAddConnector] = createContext<AddConnectorState>();

export class AddConnectorState {
  #entry = $state.raw<ConnectorSetupEntry>();
  #open = $state(false);
  #handingOff = $state(false);
  #kind = $state<UnifiedConnectorKind>();
  #choosingSdk = $state(false);
  #trigger: HTMLButtonElement | undefined;

  get open(): boolean { return this.#open; }
  get handingOff(): boolean { return this.#handingOff; }
  get kind(): UnifiedConnectorKind | undefined { return this.#kind; }
  get trigger(): HTMLButtonElement | undefined { return this.#trigger; }
  get choosingSdk(): boolean { return this.#choosingSdk; }

  get entry(): ConnectorSetupEntry | undefined { return this.#entry; }

  sdkRows(inventory: readonly UnifiedConnectorRow[]): readonly SdkConnectorRow[] {
    return this.#entry?.kind === 'sdk' ? this.#entry.items() : inventory.filter(isSdkRow);
  }

  registerSetup = (entry: ConnectorSetupEntry): (() => void) => {
    this.#entry = entry;
    return (): void => { if (this.#entry === entry) this.#entry = undefined; };
  };

  register = (trigger: HTMLButtonElement): (() => void) => {
    this.#trigger = trigger;
    return (): void => { if (this.#trigger === trigger) this.#trigger = undefined; };
  };

  show = (): void => {
    this.#kind = undefined;
    this.#choosingSdk = false;
    this.#open = true;
  };

  select = (kind: UnifiedConnectorKind): void => {
    this.#kind = kind;
  };

  reopen = (kind: UnifiedConnectorKind): void => {
    this.select(kind);
    this.#choosingSdk = false;
    this.#open = true;
  };

  chooseSdk = (): void => {
    this.#choosingSdk = true;
  };

  backToType = (): void => {
    this.#choosingSdk = false;
  };

  beginHandoff(): void {
    this.#handingOff = true;
  }

  endHandoff(): void {
    this.#handingOff = false;
  }

  close = (): void => {
    this.#open = false;
  };
}
