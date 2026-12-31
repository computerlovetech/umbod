import type { PermissionTarget } from '#lib/admin/permission-targets.js';

export function matchesSnapshot(
  view: { target: PermissionTarget; requires_opt_in: boolean },
  target: PermissionTarget,
  requiresOptIn: boolean
): boolean {
  return view.target.kind === target.kind && view.target.target_id === target.target_id && view.requires_opt_in === requiresOptIn;
}

export function initials(label: string): string {
  return label.trim().split(/\s+/).slice(0, 2).map((word) => word.slice(0, 1)).join('').toUpperCase() || '?';
}

export function saveFeedback(saving: boolean, dirty: boolean, error: string | null): {
  message: string; tone: 'saving' | 'error' | 'warning' | 'muted'; icon: string;
} {
  if (saving) return { message: 'Saving changes…', tone: 'saving', icon: '' };
  if (error) return { message: error, tone: 'error', icon: '!' };
  if (dirty) return { message: 'Unsaved changes', tone: 'warning', icon: '•' };
  return { message: 'All changes saved', tone: 'muted', icon: '✓' };
}
