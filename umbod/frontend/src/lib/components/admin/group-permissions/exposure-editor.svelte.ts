import { SvelteMap } from 'svelte/reactivity';
import type { GroupExposureChange } from '#lib/admin/group-permissions.js';
import type { ExposureMode } from '#lib/admin/tool-exposure.js';
import type { ExposureOperation } from '#lib/admin/permission-targets.js';
import { modeLabels, supportedModes } from '../tool-exposure/tool-exposure-state.svelte';
import type { SourceLabel } from './target-pickers.js';

export type Choice = GroupExposureChange['mode'];

export interface ExposureRow {
  id: string;
  name: string;
  icon: { kind: 'builtin'; provider: string } | { kind: 'connector'; url: string | undefined };
  defaultMode: ExposureMode;
  mode: Choice;
  modes?: readonly ExposureMode[];
  directOnly?: boolean;
  evidence?: {
    available: boolean;
    effective: string;
    label: SourceLabel;
    operations: readonly ExposureOperation[];
  };
  change: (choice: Choice) => void;
}

export function modeOptions(row: ExposureRow): { value: Choice; label: string; triggerLabel?: string }[] {
  if (row.evidence && !row.evidence.available) return [{ value: 'inherit', label: 'Inherit' }];
  return [
    row.evidence ? { value: 'inherit', label: 'Inherit' } : { value: 'inherit', label: `Use default · ${modeLabels[row.defaultMode]}`, triggerLabel: modeLabels[row.defaultMode] },
    ...supportedModes(row.directOnly ? ['direct'] : row.modes)
  ];
}

export function modeValue(row: ExposureRow): string {
  if (row.evidence && row.directOnly && row.mode !== 'direct' && row.mode !== 'inherit') return modeLabels[row.mode];
  return row.mode;
}

export abstract class ExposureEditor<Key> {
  protected readonly drafts = new SvelteMap<Key, Choice>();
  abstract readonly canEdit: boolean;
  abstract readonly overrides: readonly ExposureRow[];
  saving = $state(false);
  message = $state('');

  protected choice(key: Key, saved: Choice): Pick<ExposureRow, 'mode' | 'change'> {
    return {
      mode: this.drafts.get(key) ?? saved,
      change: (choice: Choice): void => {
        if (choice === saved) this.drafts.delete(key);
        else this.drafts.set(key, choice);
      }
    };
  }

  select = (row: ExposureRow, value: string): void => {
    const option = modeOptions(row).find((item) => item.value === value);
    if (!this.canEdit || !option) return;
    this.message = '';
    row.change(option.value);
  };

  reset = (): void => {
    for (const row of this.overrides) this.select(row, 'inherit');
  };
}
