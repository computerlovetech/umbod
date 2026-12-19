import type { Component } from 'svelte';
import type { PortableConnectors } from '#lib/admin/portable-connectors/port.js';
import { targetViews } from '#lib/components/domains/connectors/portable/target-views.js';
import PortableConnectorHttpAuthentication from './PortableConnectorHttpAuthentication.svelte';
import { PortableHttpAuthenticationState } from './portable-http-authentication-state.svelte.js';

export interface TargetEditor {
  readonly visible: boolean;
  readonly loading: boolean;
  readonly discoveryFailed: boolean;
  readonly pending: boolean;
  readonly busy: boolean;
  readonly valid: boolean;
  readonly changed: boolean;
  readonly open: () => () => void;
  readonly close: () => void;
  readonly dispose: () => void;
  readonly clearDrafts: () => void;
  readonly load: () => Promise<void>;
  readonly save: () => Promise<boolean>;
}

type Registration = {
  kind: string;
  label: string;
  View: Component<{ editor: TargetEditor; reload: () => Promise<void>; disabled: boolean }>;
  create: (id: string, api: PortableConnectors, blocked: () => boolean, revisionChanged: () => void) => TargetEditor;
};

const editors = targetViews<Registration>({
  kind: 'http', label: 'HTTP authentication', View: PortableConnectorHttpAuthentication,
  create: (id, api, blocked, revisionChanged) => new PortableHttpAuthenticationState(id, api, blocked, revisionChanged)
});

export type EditorStep = Readonly<{
  kind: string;
  label: string;
  View: Registration['View'];
  editor: TargetEditor;
}>;

export function targetEditors(...args: Parameters<Registration['create']>): readonly EditorStep[] {
  return editors.map(({ kind, label, View, create }) => ({ kind, label, View, editor: create(...args) }));
}
