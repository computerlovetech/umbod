import { expect, test } from 'vitest';
import { ConnectorConfigurationFormState } from './connector-configuration-form-state.svelte.js';

test('pins the edited revision across a refresh and rejects a late successful check', (): void => {
  const owner = { id: 'one', configurationRevision: 'initial' };
  const state = new ConnectorConfigurationFormState(() => owner);
  state.edit();
  owner.configurationRevision = 'newer';
  state.complete('check-valid');
  expect(state.revision).toBe('initial');
  expect(state.stale).toBe(true);
  expect(state.feedback('check-valid', undefined)?.tone).toBe('error');
});

test('edits dismiss an independent check result and save failures return to editing', (): void => {
  const state = new ConnectorConfigurationFormState(() => ({ id: 'one' }));
  state.complete('check-valid');
  expect(state.feedback('check-valid', undefined)?.tone).toBe('success');
  state.edit();
  expect(state.feedback('check-valid', undefined)).toBeUndefined();
  state.review();
  expect(state.reviewing).toBe(true);
  state.complete('failed');
  expect(state.reviewing).toBe(false);
  expect(state.feedback('failed', 'Try again later.')).toEqual({ message: 'Try again later.', tone: 'error' });
});
