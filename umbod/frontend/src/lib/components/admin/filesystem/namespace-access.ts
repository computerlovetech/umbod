import type { NamespaceLevel } from '#lib/admin/permission-targets.js';

export const accessLabels = { none: 'None', read: 'Read', read_write: 'Read and write' } satisfies Record<NamespaceLevel, string>;

export type NamespaceAccessRow = Readonly<{
  id: string;
  name: string;
  description: string;
  direct: NamespaceLevel;
  evidence?: Readonly<{ inherited: string; effective: string }>;
}>;

export function isNamespaceLevel(value: string): value is NamespaceLevel {
  return value === 'none' || value === 'read' || value === 'read_write';
}
