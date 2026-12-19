import { expect, test, vi } from 'vitest';
import { viewsFor } from '#lib/components/domains/connectors/portable/target-views.js';
import { submittedConnector, unconfiguredConnector } from '#lib/admin/portable-connectors/fixtures.test-support.js';
import { portableRow } from '#lib/admin/unified-connectors.js';
import { PortableConfigurationState } from './portable-configuration-state.svelte.js';
import { PortableConfigurationWizardState } from './portable-configuration-wizard-state.svelte.js';
import type { EditorStep, TargetEditor } from './target-editors.js';

function step(kind: string, success: boolean): EditorStep {
  const close = vi.fn();
  const editor: TargetEditor = {
    visible: true, loading: false, pending: false, busy: false, discoveryFailed: false, valid: true, changed: true,
    open: () => close, close, dispose: vi.fn(), load: vi.fn(), clearDrafts: vi.fn(),
    save: vi.fn(() => Promise.resolve(success))
  };
  return { kind, label: kind, editor, View: () => ({}) };
}

test('configuration steps keep target kinds separate and stop after an unconfirmed save', async () => {
  const lookup = step('lookup', false);
  const search = step('search', true);
  const views = viewsFor('lookup', 'search');
  const configuration = new PortableConfigurationState(portableRow(submittedConnector), {
    get: () => Promise.resolve({ ...unconfiguredConnector, fields: [], configuration: {} }),
    replace: vi.fn(), validate: vi.fn()
  });
  const wizard = new PortableConfigurationWizardState(configuration, views(lookup, search), () => Promise.resolve(true), () => false);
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
    expect(lookup.editor.save).toHaveBeenCalledOnce();
    expect(search.editor.save).not.toHaveBeenCalled();
    expect(search.editor.clearDrafts).toHaveBeenCalledOnce();
    expect(wizard.current).toBe(lookup);
  } finally {
    close();
    configuration.dispose();
  }
  expect(lookup.editor.close).toHaveBeenCalledOnce();
  expect(search.editor.close).toHaveBeenCalledOnce();
});

test('registration rejects ambiguous, missing and unsupported target editors', () => {
  const register = viewsFor('lookup', 'search');
  expect(() => register({ kind: 'lookup' })).toThrow(/Missing/);
  expect(() => register({ kind: 'lookup' }, { kind: 'lookup' })).toThrow(/Duplicate/);
  expect(() => register({ kind: 'lookup' }, { kind: 'other' })).toThrow(/unknown/);
  expect(() => viewsFor('configuration')).toThrow(/Invalid/);
});
