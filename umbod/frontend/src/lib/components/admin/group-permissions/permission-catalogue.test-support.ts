import type { PermissionTargetCatalogue } from '#lib/admin/permission-targets.js';
import { composePickers, presentations, type ManagedPicker } from './target-pickers.js';

const domains = ['connectors', 'filesystem', 'skills', 'tool_exposure'] as const;

export const catalogue: PermissionTargetCatalogue = {
  targets: [
    { kind: 'agent', administration: 'replacement', domains: domains.map((domain) => ({ domain, requires_opt_in: domain !== 'connectors' })) },
    { kind: 'group', administration: 'group_instance', domains: domains.map((domain) => ({ domain, requires_opt_in: false })) },
    { kind: 'user', administration: 'replacement', domains: domains.map((domain) => ({ domain, requires_opt_in: false })) },
    { kind: 'recipient_test', administration: 'replacement', domains: [
      { domain: 'filesystem', requires_opt_in: false }, { domain: 'skills', requires_opt_in: false }
    ] },
    { kind: 'service_test', administration: 'replacement', domains: [{ domain: 'skills', requires_opt_in: true }] }
  ]
};

export const permissionPickers = composePickers(catalogue, presentations);
export const groupPicker = permissionPickers.available[0];

export function managedPicker(kind: string): ManagedPicker {
  const picker = permissionPickers.available.find((item) => item.kind === kind);
  if (!picker || !('directory' in picker)) throw new Error('Missing test picker');
  return picker;
}
