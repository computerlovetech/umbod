import type { PublicConfiguration } from '#lib/admin/infrastructure/public-configuration.js';
import { workspaceTokensHref } from './navigation.js';

export interface WorkspaceSessionPresentation {
  readonly accountArea: 'account-menu' | 'local-control';
  readonly settings:
    | { readonly kind: 'profile'; readonly title: string }
    | { readonly kind: 'direct'; readonly title: string; readonly href: string };
  readonly accountRecovery:
    | { readonly kind: 'sign-in' }
    | { readonly kind: 'unavailable'; readonly pageMessage: string; readonly tokensMessage: string };
}

export const configuredWorkspaceSession: WorkspaceSessionPresentation = {
  accountArea: 'account-menu',
  settings: { kind: 'profile', title: 'Account settings' },
  accountRecovery: { kind: 'sign-in' }
};

const localWorkspaceSession: WorkspaceSessionPresentation = {
  accountArea: 'local-control',
  settings: { kind: 'direct', title: 'Local settings', href: workspaceTokensHref },
  accountRecovery: {
    kind: 'unavailable',
    pageMessage: 'This page is unavailable in your local workspace.',
    tokensMessage: 'Access tokens are unavailable in this workspace.'
  }
};

export function resolveWorkspaceSession(mode: PublicConfiguration['mode']): WorkspaceSessionPresentation {
  return mode === 'local' ? localWorkspaceSession : configuredWorkspaceSession;
}
