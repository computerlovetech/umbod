import { SvelteDate } from 'svelte/reactivity';
import type { Query } from './domain/activity-api.js';
import type { Dimension, Filters, Group } from './domain/activity-schemas.js';

export const views = ['Overview', 'Conversations', 'Agents', 'Models', 'Tools', 'Usage & cost', 'Collection health', 'MCP requests'] as const;
export type View = typeof views[number];
export type Period = 7 | 30 | 'custom';

const rankings: Record<View, readonly Dimension[]> = {
  Overview: ['harness', 'day'], Conversations: [], Agents: ['agent'], Models: ['model', 'provider'],
  Tools: ['tool', 'outcome'], 'Usage & cost': ['harness', 'model'], 'Collection health': [], 'MCP requests': []
};

const day = 86400000;

function periodRange(days: number): Query<'mcp'> {
  const end = (Math.floor(Date.now() / day) + 1) * day;
  return { from: new Date(end - days * day).toISOString(), to: new Date(end).toISOString() };
}

export class Selection {
  private active = $state<View>('Overview');
  private period = $state<Period>(7);
  private range = $state.raw(periodRange(7));
  private family = $state('');
  private variant = $state('');
  private filters = $state.raw<Filters>({});
  private query = $state('');
  private custom = $state(false);
  private invalid = $state(false);

  constructor(private readonly changed: () => void) {}

  get view(): View { return this.active; }
  get days(): Period { return this.period; }
  get window(): Query<'mcp'> { return this.range; }
  get editing(): boolean { return this.custom; }
  get rangeError(): boolean { return this.invalid; }
  get harness(): string { return this.family; }
  get selectedVariant(): string { return this.variant; }
  get search(): string { return this.query; }
  get dimensions(): readonly Dimension[] { return rankings[this.active]; }
  get projection(): boolean { return this.active !== 'Collection health' && this.active !== 'MCP requests'; }
  get showOperations(): boolean { return ['Overview', 'Agents', 'Tools', 'Models'].includes(this.active); }
  get labels(): string[] {
    return Object.entries(this.filters).filter(([key]): boolean => key !== 'operation')
      .map(([key, value]): string => key + ': ' + (value === '__unknown__' ? 'Unknown' : value));
  }
  get filtered(): boolean { return !!(this.family || this.query || this.labels.length); }
  get params(): Query<'operations'> {
    const operation = this.active === 'Agents' ? 'invoke_agent' : this.active === 'Tools' ? 'execute_tool' : undefined;
    return {
      ...this.range, ...(this.family && { harness: this.family }), ...(this.variant && { variant: this.variant }),
      ...(operation && { operation }), ...this.filters
    };
  }

  navigate = (view: View): void => {
    if (this.active === view) return;
    this.active = view;
    this.resetLocal();
  };

  selectHarness = (family: string): void => {
    this.family = family;
    this.variant = '';
    this.resetLocal();
  };

  selectVariant = (variant: string): void => {
    this.variant = variant;
    this.resetLocal();
  };

  narrow = (dimension: Dimension, group: Group): void => {
    if (dimension === 'harness') return this.selectHarness(group.filters.harness ?? '');
    this.filters = { ...this.filters, ...group.filters };
    this.changed();
  };

  find = (query: string): void => {
    this.query = query;
    this.changed();
  };

  private resetLocal(): void {
    this.filters = {};
    this.query = '';
    this.changed();
  }

  editRange = (): void => {
    this.custom = !this.custom;
    this.invalid = false;
  };

  updateRange(): void {
    if (this.period !== 'custom') this.range = periodRange(this.period);
  }

  selectPeriod = (period: 7 | 30): void => {
    this.period = period;
    this.custom = false;
    this.updateRange();
    this.changed();
  };

  applyRange = (start: string, end: string): void => {
    const duration = Date.parse(end) - Date.parse(start);
    this.invalid = !(duration > 0 && duration <= 90 * day);
    if (this.invalid) return;
    this.range = { from: new SvelteDate(start).toISOString(), to: new SvelteDate(end).toISOString() };
    this.period = 'custom';
    this.custom = false;
    this.changed();
  };
}
