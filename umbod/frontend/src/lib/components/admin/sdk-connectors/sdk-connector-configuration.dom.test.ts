import { webcrypto } from 'node:crypto';
import { stubDecisionLocks } from '#lib/components/standalone-setup/decision-locks.test-support.js';
import { completed, reviewApi } from './binding-reviews.test-support.js';
import { mount, tick, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
import { ConfigurationDraft } from '#lib/components/domains/connectors/sdk/configuration-draft.js';
import { targetEditors } from './target-editors.js';
import { revisionPair, submittedConnector, unconfiguredConnector } from '#lib/admin/sdk-connectors/fixtures.test-support.js';
import type { SdkConnectorConfiguration as Configuration } from '#lib/admin/sdk-connectors/domain/schemas.js';
import type { SdkConnectors } from '#lib/admin/sdk-connectors/port.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { sdkRow } from '#lib/admin/unified-connectors.js';
import SdkConnectorConfiguration from './SdkConnectorConfiguration.svelte';
import { SdkConfigurationWizardState } from './sdk-configuration-wizard-state.svelte.js';
import { SdkConfigurationState } from './sdk-configuration-state.svelte.js';

let component: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
});

type ConfigurationApi = SdkConnectors['configuration'];

function show(api: Pick<ConfigurationApi, 'get'> & Partial<Pick<ConfigurationApi, 'validate' | 'testConnection'>>, reviews: ReturnType<typeof reviewApi>): void {
  const editors = targetEditors(() => false);
  component = mount(SdkConnectorConfiguration, {
    target: document.body,
    props: {
      wizard: new SdkConfigurationWizardState(new SdkConfigurationState(sdkRow(submittedConnector), {
        ...api,
        testConnection: api.testConnection ?? (() => Promise.reject(new Error('Unexpected connection test'))),
        validate: api.validate ?? (() => Promise.reject(new Error('Unexpected configuration check')))
      }, undefined, () => api.validate !== undefined), editors, () => Promise.resolve(true), () => false,
      reviews)
    }
  });
}

function control<ElementType extends Element>(selector: string): ElementType {
  const element = document.querySelector<ElementType>(selector);
  if (!element) throw new Error(`Missing control: ${selector}`);
  return element;
}

function submit(): void {
  control('form').dispatchEvent(new SubmitEvent('submit', { bubbles: true, cancelable: true }));
}

function probeButton(): HTMLButtonElement {
  const match = Array.from(document.querySelectorAll('button')).find((button) => button.textContent.trim() === 'Test connection');
  if (!match) throw new Error('Missing saved connection test');
  return match;
}

const saved = {
  ...unconfiguredConnector, connection_test: true, configuration: { workspace: 'Stored', mode: 'review' }
};

test('tests an unpublished saved connection only on demand and drops results after editing', async (): Promise<void> => {
  const pending = Promise.withResolvers<{ status: 'success' }>();
  const testConnection = vi.fn<ConfigurationApi['testConnection']>().mockReturnValueOnce(pending.promise);
  const reviews = reviewApi();
  show({ get: () => Promise.resolve(saved), testConnection }, reviews);
  await vi.waitFor(() => expect(probeButton().disabled).toBe(false));
  expect(testConnection).not.toHaveBeenCalled();
  const button = probeButton();
  button.click();
  button.click();
  await tick();
  expect(testConnection).toHaveBeenCalledExactlyOnceWith(submittedConnector.connector_id, saved.revision, expect.any(AbortSignal));
  const workspace = control<HTMLInputElement>('input[name="workspace"]');
  workspace.value = 'Changed';
  workspace.dispatchEvent(new Event('input', { bubbles: true }));
  expect(testConnection.mock.calls[0][2].aborted).toBe(true);
  pending.resolve({ status: 'success' });
  await tick();
  expect(document.body.textContent).not.toContain('Connection successful.');
  expect(probeButton().disabled).toBe(true);
  expect(reviews.prepare).not.toHaveBeenCalled();
});

test('shows only safe test results and requires a reload after a stale probe', async (): Promise<void> => {
  const testConnection = vi.fn<ConfigurationApi['testConnection']>()
    .mockResolvedValueOnce({ status: 'success' })
    .mockResolvedValueOnce({ status: 'failed' })
    .mockRejectedValueOnce(new HttpError(409, 'private detail', {}));
  show({ get: () => Promise.resolve(saved), testConnection }, reviewApi());
  await vi.waitFor(() => expect(probeButton().disabled).toBe(false));
  for (const message of ['Connection successful.', 'Connection test failed.', 'Reload the saved configuration']) {
    probeButton().click();
    await vi.waitFor(() => expect(document.body.textContent).toContain(message));
  }
  expect(probeButton().disabled).toBe(true);
  expect(document.body.textContent).not.toContain('private detail');
  expect(testConnection).toHaveBeenCalledTimes(3);
});

test('reviews exact scalar values without silently rounding invalid numeric input', async (): Promise<void> => {
  const reviews = reviewApi();
  show({ get: () => Promise.resolve({
    ...unconfiguredConnector, configuration: { enabled: true, count: 0, rate: 0.25, note: '' },
    fields: [
      { name: 'enabled', label: 'Enabled', type: 'boolean', choices: [], writeOnly: false, required: false },
      { name: 'count', label: 'Count', type: 'integer', minimum: 0, choices: [], writeOnly: false, required: true },
      { name: 'rate', label: 'Rate', type: 'number', maximum: 1, choices: [], writeOnly: false, required: true },
      { name: 'note', label: 'Note', type: 'string', min_length: 0, max_length: 10, choices: [], writeOnly: false, required: false }
    ]
  }) }, reviews);
  await vi.waitFor(() => expect(control<HTMLButtonElement>('button[type="submit"]').disabled).toBe(true));
  expect(document.body.textContent).not.toContain('Test connection');
  control<HTMLButtonElement>('[role="combobox"]').click();
  await tick();
  const option = Array.from(document.querySelectorAll<HTMLElement>('[role="option"]')).find((node) => node.textContent.trim() === 'false');
  if (!option) throw new Error('Missing false choice');
  option.click();
  await tick();
  for (const [name, invalid, valid] of [
    ['count', '9007199254740993', '0'], ['count', '1.2', '0'], ['count', '-1', '0'],
    ['rate', '0.10000000000000001', '0.1'], ['rate', '1e-500', '0.1'], ['rate', '1.1', '0.1']
  ]) {
    const input = control<HTMLInputElement>(`input[name="${name}"]`);
    input.value = invalid;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    submit();
    await tick();
    expect(input.getAttribute('aria-invalid')).toBe('true');
    expect(reviews.prepare).not.toHaveBeenCalled();
    input.value = valid;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    await tick();
  }
  submit();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Review configuration changes'));
  expect(reviews.prepare.mock.calls[0][1].configuration).toEqual({ enabled: false, count: 0, rate: 0.1, note: '' });
  expect(Array.from(document.querySelectorAll('code.setting'), (node) => node.textContent)).toEqual(['false', '0', '0.1', '""']);
});

test('validates the submitted fields, saves only configuration and reloads the saved values', async (): Promise<void> => {
  let persisted = unconfiguredConnector;
  const pending = Promise.withResolvers<Configuration>();
  const get = vi.fn<SdkConnectors['configuration']['get']>(() => Promise.resolve(persisted));
  const reviews = reviewApi();
  reviews.decide.mockImplementationOnce(async (review) => {
    persisted = await pending.promise;
    return completed(review);
  });
  const api = { get };
  show(api, reviews);
  await vi.waitFor(() => expect(document.querySelector('form')).not.toBeNull());
  expect(document.body.textContent).not.toMatch(/Credentials|Publish|Activate|Configuration check/i);
  submit();
  await tick();
  expect(reviews.prepare).not.toHaveBeenCalled();
  expect(document.body.textContent).toContain('Mode is required.');

  const workspace = control<HTMLInputElement>('input[type="text"]');
  workspace.value = 'Test workspace';
  workspace.dispatchEvent(new Event('input', { bubbles: true }));
  control<HTMLButtonElement>('[role="combobox"]').click();
  await tick();
  const preview = Array.from(document.querySelectorAll<HTMLLIElement>('[role="option"]')).find((option) => option.textContent.trim() === 'preview');
  if (!preview) throw new Error('Missing Mode value');
  preview.click();
  await tick();

  const validate = vi.spyOn(ConfigurationDraft.prototype, 'validate');
  submit();
  submit();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Review configuration changes'));
  expect(validate).toHaveBeenCalledOnce();
  expect(reviews.decide).not.toHaveBeenCalled();
  expect(reviews.prepare).toHaveBeenCalledExactlyOnceWith(
    submittedConnector.connector_id, {
      configuration: { workspace: 'Test workspace', mode: 'preview' }, expected_revision: unconfiguredConnector.revision,
      expected_active_revision_id: revisionPair.expected_active_revision_id, http_targets: {}
    }, expect.any(AbortSignal)
  );
  stubDecisionLocks();
  vi.stubGlobal('crypto', webcrypto);
  const confirm = Array.from(document.querySelectorAll('button')).find((candidate) => candidate.textContent.trim() === 'Confirm and save');
  if (!confirm) throw new Error('Missing decision');
  confirm.click();
  pending.resolve({ ...unconfiguredConnector, configuration: { workspace: 'Test workspace', mode: 'preview' } });
  await vi.waitFor(() => expect(document.body.textContent).toContain('Configuration saved.'));

  if (!component) throw new Error('Configuration form is not mounted');
  await unmount(component);
  show(api, reviews);
  await vi.waitFor(() => expect(control<HTMLInputElement>('input[type="text"]').value).toBe('Test workspace'));
  expect(control('[role="combobox"]').textContent).toContain('preview');
  expect(get).toHaveBeenCalledTimes(3);
});

test.each([
  [new HttpError(401, 'raw server detail', {}), 'Sign in again to check this configuration.'],
  [new HttpError(403, 'raw server detail', {}), 'You do not have permission to check this configuration.'],
  [new HttpError(409, 'raw server detail', { detail: { code: 'sdk_runtime_not_eligible', reason: 'unsupported_inventory' } }), 'Runtime unsupported for this tool inventory'],
  [new HttpError(503, 'raw server detail', {}), 'Configuration check is unavailable. Try again later.']
])('shows safe, actionable check feedback without persisting the draft', async (error, message): Promise<void> => {
  const detail = { ...unconfiguredConnector, configuration: { workspace: 'Stored', mode: 'review' } };
  const reviews = reviewApi();
  show({ get: () => Promise.resolve(detail), validate: () => Promise.reject(error) }, reviews);
  await vi.waitFor(() => expect(document.querySelector('form')).not.toBeNull());
  const workspace = control<HTMLInputElement>('input[type="text"]');
  workspace.value = 'Draft';
  workspace.dispatchEvent(new Event('input', { bubbles: true }));
  const check = Array.from(document.querySelectorAll('button')).find((button) => button.textContent.trim() === 'Check settings');
  if (!check) throw new Error('Missing settings diagnostic');
  check.click();
  await vi.waitFor(() => expect(control('[role="alert"]').textContent).toContain(message));
  expect(document.body.textContent).not.toContain('raw server detail');
  expect(reviews.prepare).not.toHaveBeenCalled();
  expect(workspace.value).toBe('Draft');
  expect(control<HTMLButtonElement>('button[type="submit"]').disabled).toBe(false);
});

test('shows a distinct load failure with a retry and keeps the draft after a save failure', async (): Promise<void> => {
  const get = vi.fn<SdkConnectors['configuration']['get']>()
    .mockRejectedValueOnce(new Error('Unavailable'))
    .mockResolvedValue({ ...unconfiguredConnector, configuration: { workspace: 'Stored', mode: 'review' } });
  const reviews = reviewApi();
  reviews.prepare.mockRejectedValue(new HttpError(422, 'Rejected', {}));
  show({ get }, reviews);
  expect(document.body.textContent).toContain('Loading configuration…');
  await vi.waitFor(() => expect(document.body.textContent).toContain('Could not load'));
  const retry = Array.from(document.querySelectorAll('button')).find((button) => button.textContent.trim() === 'Reload configuration');
  if (!retry) throw new Error('Missing reload control');
  retry.click();
  await vi.waitFor(() => expect(control<HTMLInputElement>('input[type="text"]').value).toBe('Stored'));
  const workspace = control<HTMLInputElement>('input[type="text"]');
  workspace.value = 'Unsaved';
  workspace.dispatchEvent(new Event('input', { bubbles: true }));
  submit();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Could not save'));
  expect(workspace.value).toBe('Unsaved');
});
test('shows only the rejected declared field without unsafe server details', async (): Promise<void> => {
  const stored = { ...unconfiguredConnector, configuration: { workspace: 'Stored', mode: 'review' } };
  const reviews = reviewApi();
  reviews.prepare.mockRejectedValue(new HttpError(422, 'private', { detail: { code: 'invalid_value', field: 'workspace' } }));
  show({ get: () => Promise.resolve(stored) }, reviews);
  await vi.waitFor(() => expect(control<HTMLInputElement>('input[type="text"]').value).toBe('Stored'));
  const workspace = control<HTMLInputElement>('input[type="text"]');
  workspace.value = 'Changed';
  workspace.dispatchEvent(new Event('input', { bubbles: true }));
  submit();
  await vi.waitFor(() => expect(workspace.getAttribute('aria-invalid')).toBe('true'));
  expect(document.body.textContent).toContain('rejected this value');
  expect(document.body.textContent).not.toContain('private');
  expect(reviews.decide).not.toHaveBeenCalled();
});
