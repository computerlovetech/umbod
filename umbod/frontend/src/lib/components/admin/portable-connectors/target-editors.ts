import type { Component } from 'svelte';
import { emptyTargetChanges, type PortableConfigurationChanges } from '#lib/admin/portable-connectors/domain/schemas.js';
import type { PortableConnectorConfiguration } from '#lib/admin/portable-connectors/domain/schemas.js';
import { targetViews } from '#lib/components/domains/connectors/portable/target-views.js';
import PortableConnectorHttpAuthentication from './PortableConnectorHttpAuthentication.svelte';
import { PortableHttpAuthenticationState } from './portable-http-authentication-state.svelte.js';

export type TargetChanges = Omit<PortableConfigurationChanges, 'configuration' | 'expected_revision'>;

export interface TargetEditor {
  readonly visible: boolean;
  readonly busy: boolean;
  readonly valid: boolean;
  readonly changed: boolean;
  readonly accept: (snapshot: PortableConnectorConfiguration, saved: boolean) => void;
  readonly close: () => void;
  readonly clearSecrets: () => void;
  readonly activeRevision: string | undefined;
  readonly apply: (command: TargetChanges) => TargetChanges;
}

type Registration = {
  kind: string;
  label: string;
  View: Component<{ editor: TargetEditor; disabled: boolean }>;
  create: (blocked: () => boolean) => TargetEditor;
};

const editors = targetViews<Registration>({
  kind: 'http', label: 'HTTP authentication', View: PortableConnectorHttpAuthentication,
  create: (blocked) => new PortableHttpAuthenticationState(blocked)
});

export type EditorStep = Readonly<{
  kind: string;
  label: string;
  View: Registration['View'];
  editor: TargetEditor;
}>;

export function targetChanges(steps: readonly EditorStep[]): TargetChanges | undefined {
  const revision = steps[0]?.editor.activeRevision;
  if (!revision || steps.some(({ editor }) => !editor.valid || editor.busy || editor.activeRevision !== revision)) return undefined;
  return steps.reduce<TargetChanges>((command, { editor }) => editor.apply(command), emptyTargetChanges(revision));
}

export function targetEditors(...args: Parameters<Registration['create']>): readonly EditorStep[] {
  return editors.map(({ kind, label, View, create }) => ({ kind, label, View, editor: create(...args) }));
}
