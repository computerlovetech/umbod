import { expect, test, vi } from 'vitest';
import { viewsFor } from '#lib/components/domains/connectors/portable/target-views.js';
import { revisionPair, submittedConnector, unconfiguredConnector } from '#lib/admin/portable-connectors/fixtures.test-support.js';
import { portableRow } from '#lib/admin/unified-connectors.js';
import { PortableConfigurationState } from './portable-configuration-state.svelte.js';
import { PortableConfigurationWizardState } from './portable-configuration-wizard-state.svelte.js';
import type { EditorStep, TargetEditor } from './target-editors.js';

function step(kind: string): EditorStep {
  const close = vi.fn();
  const editor: TargetEditor = {
    visible: true, busy: false, valid: true, changed: true,
    accept: vi.fn(), close, clearSecrets: vi.fn(),
    activeRevision: revisionPair.expected_active_revision_id,
    apply: (command) => ({
      ...command, http_targets: { ...command.http_targets, [kind]: { origin: `https://${kind}.example`, authentication_type: 'none' } }
    })
  };
  return { kind, label: kind, editor, View: () => ({}) };
}

test('configuration steps submit every target kind once without confirming any after an uncertain save', async (): Promise<void> => {
  const lookup = step('lookup');
  const search = step('search');
  const views = viewsFor('lookup', 'search');
  const replace = vi.fn().mockRejectedValue(new Error('Unavailable'));
  const configuration = new PortableConfigurationState(portableRow(submittedConnector), {
    get: () => Promise.resolve({ ...unconfiguredConnector, fields: [], configuration: {} }),
    replace, validate: vi.fn()
  });
  const wizard = new PortableConfigurationWizardState(configuration, views(lookup, search), () => Promise.resolve(true), () => false,
    { prepare: vi.fn(), inspect: vi.fn(), decide: vi.fn() });
  const close = wizard.open();
  try {
    await vi.waitFor(() => expect(configuration.status).toBe('ready'));
    expect(wizard.current).toBe(lookup);
    await wizard.advance();
    expect(wizard.current).toBe(search);
    wizard.back();
    expect(wizard.current).toBe(lookup);
    await wizard.advance();
    await wizard.advance();
    expect(replace).toHaveBeenCalledExactlyOnceWith(submittedConnector.connector_id, {
      expected_revision: unconfiguredConnector.revision, expected_active_revision_id: revisionPair.expected_active_revision_id,
      http_targets: {
        lookup: { origin: 'https://lookup.example', authentication_type: 'none' },
        search: { origin: 'https://search.example', authentication_type: 'none' }
      }
    }, expect.any(AbortSignal));
    for (const { editor } of [lookup, search]) {
      expect(editor.accept).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ http_authentication: unconfiguredConnector.http_authentication }), false);
      expect(editor.clearSecrets).toHaveBeenCalledOnce();
      expect(editor.close).toHaveBeenCalledOnce();
    }
    expect(wizard.current).toBe(lookup);
  } finally {
    close();
    configuration.dispose();
  }
});

test('invalid settings return to configuration without consuming staged credentials', async (): Promise<void> => {
  const target = step('lookup');
  const stored = { ...unconfiguredConnector, configuration: { workspace: 'Stored', mode: 'review' } };
  const replace = vi.fn().mockResolvedValue(stored);
  const configuration = new PortableConfigurationState(portableRow(submittedConnector), {
    get: () => Promise.resolve(stored), replace, validate: vi.fn()
  });
  const wizard = new PortableConfigurationWizardState(configuration, [target], () => Promise.resolve(true), () => false,
    { prepare: vi.fn(), inspect: vi.fn(), decide: vi.fn() });
  await wizard.reloadConfiguration();
  await wizard.advance();
  expect(wizard.current).toBe(target);
  const [workspace] = configuration.fields;
  configuration.change(workspace, '');
  await wizard.advance();
  expect(wizard.step.kind).toBe('configuration');
  expect(replace).not.toHaveBeenCalled();
  expect(target.editor.clearSecrets).not.toHaveBeenCalled();

  configuration.change(workspace, 'Corrected');
  await wizard.advance();
  await wizard.advance();
  expect(target.editor.clearSecrets).toHaveBeenCalledBefore(replace);
  expect(replace).toHaveBeenCalledExactlyOnceWith(submittedConnector.connector_id, expect.objectContaining({
    configuration: { workspace: 'Corrected', mode: 'review' }
  }), expect.any(AbortSignal));
});

test('registration rejects ambiguous, missing and unsupported target editors', () => {
  const register = viewsFor('lookup', 'search');
  expect(() => register({ kind: 'lookup' })).toThrow(/Missing/);
  expect(() => register({ kind: 'lookup' }, { kind: 'lookup' })).toThrow(/Duplicate/);
  expect(() => register({ kind: 'lookup' }, { kind: 'other' })).toThrow(/unknown/);
  expect(() => viewsFor('configuration')).toThrow(/Invalid/);
});
