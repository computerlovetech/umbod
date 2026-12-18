import { describe, expect, test } from 'vitest';
import { ConnectorConfigurationFormState } from '#lib/components/admin/connectors/connector-configuration-form-state.svelte.js';

describe('connector configuration form state', () => {
  test('pins the edited revision across a refresh and rejects a late successful check', (): void => {
    const owner = { id: 'one', configurationRevision: 'initial' };
    const state = new ConnectorConfigurationFormState(() => owner);
    state.pinDraft();
    state.replaceCurrentSignature('initial:workspace=acme');
    owner.configurationRevision = 'newer';
    state.markChecked('initial:workspace=acme');
    expect(state.revision).toBe('initial');
    expect(state.saveEnabled).toBe(false);
    expect(state.checkedSignature).toBeNull();
    expect(state.feedback('check-valid', undefined).tone).toBe('error');
  });

  test('allows saving only after the current form signature has passed a check', () => {
    const state = new ConnectorConfigurationFormState(() => ({ id: 'one' }));

    state.replaceCurrentSignature('workspace=acme&token=secret');

    expect(state.saveEnabled).toBe(false);

    state.markChecked('workspace=acme&token=secret');

    expect(state.saveEnabled).toBe(true);
  });

  test('disables saving when form values change after a successful check', () => {
    const state = new ConnectorConfigurationFormState(() => ({ id: 'one' }));

    state.replaceCurrentSignature('workspace=acme&token=secret');
    state.markChecked('workspace=acme&token=secret');
    state.replaceCurrentSignature('workspace=acme&token=changed');

    expect(state.saveEnabled).toBe(false);
    expect(state.feedback('check-valid', undefined)).toEqual({
      message: 'Run configuration check before saving.',
      tone: 'warning'
    });
  });
});
