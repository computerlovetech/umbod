import type { ConnectorCapability, ConnectorPermissionTarget } from '#lib/admin/group-permissions.js';
import type { ConnectorEditor } from './connector-editor.svelte';

export class CapabilityPicker {
  constructor(
    private readonly state: () => ConnectorEditor,
    private readonly connector: () => ConnectorPermissionTarget
  ) {}

  get managed(): boolean { return this.state().group === null; }

  sources({ kind, key }: ConnectorCapability): string[] {
    const state = this.state();
    return state.sourceLabels({ connectorId: this.connector().id, kind, key });
  }

  get saving(): boolean {
    return this.state().saving;
  }

  granted = ({ kind, key }: ConnectorCapability): boolean =>
    this.state().capabilityIsGranted({ connectorId: this.connector().id, kind, key });

  set = (items: readonly ConnectorCapability[], checked: boolean): void =>
    this.state().setCapabilityPermissions(this.connector().id, items, checked);

  selection = (items: readonly ConnectorCapability[]): { checked: boolean; indeterminate: boolean } => {
    const count = items.filter(this.granted).length;
    return { checked: count > 0 && count === items.length, indeterminate: count > 0 && count < items.length };
  };

  ratio = (items: readonly ConnectorCapability[]): string => `${items.filter(this.granted).length}/${items.length}`;

  all = $derived.by(() => this.connector().capabilities);
  groups = $derived({
    tools: this.all.filter((item) => item.kind === 'tool'),
    resources: this.all.filter((item) => item.kind === 'resource' || item.kind === 'resource_template'),
    prompts: this.all.filter((item) => item.kind === 'prompt')
  });
}

export class CapabilitySearch {
  query = $state('');
  term = $derived(this.query.trim().toLowerCase());

  search = (value: string): void => {
    this.query = value;
  };

  matches = ({ label, key, description }: ConnectorCapability): boolean =>
    [label, key, description].some((value) => value.toLowerCase().includes(this.term));
}
