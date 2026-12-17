import type { Dimension, Group, Harness, Operation } from './domain/activity-schemas.js';

export const headings: Record<Dimension, string> = {
  harness: 'By harness', day: 'Daily operations', agent: 'Agent invocations', provider: 'Providers',
  model: 'Requested models', tool: 'Tool executions', outcome: 'Execution outcomes', variant: 'Variants', operation: 'Operations'
};

export function utc(time: string): string {
  return new Date(time).toISOString().slice(0, 19).replace('T', ' ') + ' UTC';
}

export function duration(value: number): string {
  if (value > 0 && value < 0.1) return '<0.1 ms';
  return value.toLocaleString('en', { maximumFractionDigits: 1 }) + ' ms';
}

export function readable(name: string): string {
  const label = name.replace(/^umbod\./, '').replaceAll('_', ' ');
  return label.charAt(0).toUpperCase() + label.slice(1);
}

export function pendingAge(seconds: number | null): string {
  if (seconds === null) return 'None';
  if (seconds > 0 && seconds < 1) return '<1 s';
  const units: [number, string][] = [[86400, 'd'], [3600, 'h'], [60, 'min'], [1, 's']];
  const parts: string[] = [];
  for (const [size, label] of units) {
    const value = Math.floor(seconds / size);
    if (value) parts.push(value + ' ' + label);
    if (parts.length === 2) break;
    seconds %= size;
  }
  return parts.join(' ') || '0 s';
}

export function identity(harness: Harness, variant: string | null): string {
  return [harness.display_name, variant, harness.version].filter(Boolean).join(' · ');
}

export function icon(key: string | null): string {
  if (key === 'terminal') return '›_';
  if (key === 'desktop') return '▣';
  return '◇';
}

export function groupLabel(row: Group, dimension: Dimension, harnesses: readonly Harness[]): string {
  const { provider, harness } = row.filters;
  if (dimension === 'model') return [provider === '__unknown__' ? 'Unknown provider' : provider, row.label].join(' · ');
  if (dimension === 'agent') {
    const name = harnesses.find((item): boolean => item.id === harness)?.display_name ?? harness;
    return [name, row.label, row.filters.agent !== row.label ? row.filters.agent : ''].filter(Boolean).join(' · ');
  }
  return dimension === 'outcome' ? readable(row.label) : row.label;
}

export function detailFields(operation: Operation): readonly [string, string][] {
  const fields: [string, string | null][] = [
    ['Harness', identity(operation.harness, operation.variant)], ['Operation', readable(operation.kind)],
    ['Outcome', readable(operation.outcome)], ['Time', utc(operation.event_time)], ['Time basis', readable(operation.time_basis)],
    ['Agent', operation.agent], ['Provider', operation.provider], ['Requested model', operation.model],
    ['Response model', operation.response_model], ['Tool', operation.tool], ['Conversation', operation.conversation_id],
    ['Parent operation', operation.parent_id], ['Operation ID', operation.id]
  ];
  return fields.filter((pair): pair is [string, string] => pair[1] !== null);
}
