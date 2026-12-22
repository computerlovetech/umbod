import { mount, tick, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
import { ConfigurationDraft } from '#lib/components/domains/connectors/portable/configuration-draft.js';
import { targetEditors } from './target-editors.js';
import { revisionPair, submittedConnector, unconfiguredConnector } from '#lib/admin/portable-connectors/fixtures.test-support.js';
import type { PortableConnectorConfiguration as Configuration } from '#lib/admin/portable-connectors/domain/schemas.js';
import type { PortableConnectors } from '#lib/admin/portable-connectors/port.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { portableRow } from '#lib/admin/unified-connectors.js';
import PortableConnectorConfiguration from './PortableConnectorConfiguration.svelte';
import { PortableConfigurationWizardState } from './portable-configuration-wizard-state.svelte.js';
import { PortableConfigurationState } from './portable-configuration-state.svelte.js';

let component: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  vi.restoreAllMocks();
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
});

type ConfigurationApi = PortableConnectors['configuration'];

function show(api: Pick<ConfigurationApi, 'get' | 'replace'> & Partial<Pick<ConfigurationApi, 'validate'>>): void {
  const editors = targetEditors(() => false);
  component = mount(PortableConnectorConfiguration, {
    target: document.body,
    props: {
      wizard: new PortableConfigurationWizardState(new PortableConfigurationState(portableRow(submittedConnector), {
        ...api,
        validate: api.validate ?? (() => Promise.reject(new Error('Unexpected configuration check')))
      }, undefined, () => api.validate !== undefined), editors, () => Promise.resolve(true), () => false,
      { prepare: vi.fn(), inspect: vi.fn(), decide: vi.fn() })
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

test('validates the submitted fields, saves only configuration and reloads the saved values', async (): Promise<void> => {
  let persisted = unconfiguredConnector;
  const pending = Promise.withResolvers<Configuration>();
  const get = vi.fn<PortableConnectors['configuration']['get']>(() => Promise.resolve(persisted));
  const replace = vi.fn<PortableConnectors['configuration']['replace']>(async (_id, { configuration = {} }) => {
    await pending.promise;
    persisted = { ...unconfiguredConnector, connector: { ...submittedConnector, configured: true }, configuration };
    return persisted;
  });
  const api = { get, replace };
  show(api);
  await vi.waitFor(() => expect(document.querySelector('form')).not.toBeNull());
  expect(document.body.textContent).not.toMatch(/Credentials|Publish|Activate|Configuration check/i);
  submit();
  await tick();
  expect(replace).not.toHaveBeenCalled();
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
  await tick();
  expect(validate).toHaveBeenCalledOnce();
  expect(control<HTMLButtonElement>('button[type="submit"]').disabled).toBe(true);
  expect(replace).toHaveBeenCalledExactlyOnceWith(
    submittedConnector.connector_id, {
      configuration: { workspace: 'Test workspace', mode: 'preview' }, expected_revision: unconfiguredConnector.revision,
      expected_active_revision_id: revisionPair.expected_active_revision_id, http_targets: {}
    }, expect.any(AbortSignal)
  );
  pending.resolve(unconfiguredConnector);
  await vi.waitFor(() => expect(document.body.textContent).toContain('Configuration saved.'));

  if (!component) throw new Error('Configuration form is not mounted');
  await unmount(component);
  show(api);
  await vi.waitFor(() => expect(control<HTMLInputElement>('input[type="text"]').value).toBe('Test workspace'));
  expect(control('[role="combobox"]').textContent).toContain('preview');
  expect(get).toHaveBeenCalledTimes(2);
});

test.each([
  [new HttpError(401, 'raw server detail', {}), 'Sign in again to check this configuration.'],
  [new HttpError(403, 'raw server detail', {}), 'You do not have permission to check this configuration.'],
  [new HttpError(409, 'raw server detail', { detail: { code: 'portable_runtime_not_eligible', reason: 'unsupported_inventory' } }), 'Runtime unsupported for this tool inventory'],
  [new HttpError(503, 'raw server detail', {}), 'Configuration check is unavailable. Try again later.']
])('shows safe, actionable check feedback without persisting the draft', async (error, message): Promise<void> => {
  const detail = { ...unconfiguredConnector, configuration: { workspace: 'Stored', mode: 'review' } };
  const replace = vi.fn<PortableConnectors['configuration']['replace']>();
  show({ get: () => Promise.resolve(detail), replace, validate: () => Promise.reject(error) });
  await vi.waitFor(() => expect(document.querySelector('form')).not.toBeNull());
  const workspace = control<HTMLInputElement>('input[type="text"]');
  workspace.value = 'Draft';
  workspace.dispatchEvent(new Event('input', { bubbles: true }));
  const check = Array.from(document.querySelectorAll('button')).find((button) => button.textContent.trim() === 'Check settings');
  if (!check) throw new Error('Missing settings diagnostic');
  check.click();
  await vi.waitFor(() => expect(control('[role="alert"]').textContent).toContain(message));
  expect(document.body.textContent).not.toContain('raw server detail');
  expect(replace).not.toHaveBeenCalled();
  expect(workspace.value).toBe('Draft');
  expect(control<HTMLButtonElement>('button[type="submit"]').disabled).toBe(false);
});

test('shows a distinct load failure with a retry and keeps the draft after a save failure', async (): Promise<void> => {
  const get = vi.fn<PortableConnectors['configuration']['get']>()
    .mockRejectedValueOnce(new Error('Unavailable'))
    .mockResolvedValue({ ...unconfiguredConnector, configuration: { workspace: 'Stored', mode: 'review' } });
  const replace = vi.fn<PortableConnectors['configuration']['replace']>().mockRejectedValue(new HttpError(422, 'Rejected', {}));
  show({ get, replace });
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

test('requires a reload before retrying a write whose result was not confirmed', async (): Promise<void> => {
  const stored = { ...unconfiguredConnector, configuration: { workspace: 'Stored', mode: 'review' } };
  const get = vi.fn<PortableConnectors['configuration']['get']>()
    .mockResolvedValueOnce(stored)
    .mockResolvedValue({ ...stored, configuration: { ...stored.configuration, workspace: 'Committed' } });
  const replace = vi.fn<PortableConnectors['configuration']['replace']>()
    .mockRejectedValue(new HttpError(503, 'Unavailable', { detail: { code: 'configuration_write_unconfirmed' } }));
  show({ get, replace });
  await vi.waitFor(() => expect(control<HTMLInputElement>('input[type="text"]').value).toBe('Stored'));
  const workspace = control<HTMLInputElement>('input[type="text"]');
  workspace.value = 'Changed';
  workspace.dispatchEvent(new Event('input', { bubbles: true }));
  submit();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Could not confirm the save.'));
  expect(control<HTMLButtonElement>('button[type="submit"]').disabled).toBe(true);
  submit();
  expect(replace).toHaveBeenCalledTimes(1);
  const reload = Array.from(document.querySelectorAll('button')).find((button) => button.textContent.trim() === 'Reload configuration');
  if (!reload) throw new Error('Missing reload control');
  reload.click();
  await vi.waitFor(() => expect(control<HTMLInputElement>('input[type="text"]').value).toBe('Committed'));
  expect(control<HTMLButtonElement>('button[type="submit"]').disabled).toBe(true);
});
