import type { Component } from 'svelte';
import { emptyTargetChanges, type SdkConfigurationChanges } from '#lib/admin/sdk-connectors/domain/schemas.js';
import type { SdkConnectorConfiguration } from '#lib/admin/sdk-connectors/domain/schemas.js';
import { targetViews } from '#lib/components/domains/connectors/sdk/target-views.js';
import SdkConnectorHttpAuthentication from './SdkConnectorHttpAuthentication.svelte';
import { SdkHttpAuthenticationState } from './sdk-http-authentication-state.svelte.js';

export type TargetChanges = Omit<SdkConfigurationChanges, 'configuration' | 'expected_revision'>;

export interface TargetEditor {
  readonly visible: boolean;
  readonly busy: boolean;
  readonly valid: boolean;
  readonly changed: boolean;
  readonly accept: (snapshot: SdkConnectorConfiguration) => void;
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
  kind: 'http', label: 'HTTP authentication', View: SdkConnectorHttpAuthentication,
  create: (blocked) => new SdkHttpAuthenticationState(blocked)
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
