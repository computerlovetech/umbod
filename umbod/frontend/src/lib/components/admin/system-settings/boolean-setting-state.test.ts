import { expect, test, vi } from 'vitest';
import { SchemaValidationError } from '#lib/admin/infrastructure/transport.js';
import type { BooleanSettingAdministration } from '#lib/admin/system-settings/boolean-setting-port.js';
import type { BooleanSetting } from '#lib/admin/system-settings/domain/boolean-setting.js';
import { PortableConnectorSettingsState } from './portable-connector-settings-state.svelte';
import { toggleSnapshot } from './settings.test-support';

test.each(['discard', 'toggle back'])('reloads after a lost write response on %s', async (action: string): Promise<void> => {
  const pending = Promise.withResolvers<BooleanSetting>();
  const get = vi.fn<BooleanSettingAdministration['get']>()
    .mockResolvedValueOnce(toggleSnapshot(false, 'initial'))
    .mockReturnValueOnce(pending.promise);
  const update = vi.fn<BooleanSettingAdministration['update']>().mockRejectedValue(new Error('Connection lost'));
  const control = new PortableConnectorSettingsState({ get, update });
  await control.load();
  control.change(true);
  await control.save();
  expect(control.failure).toBeDefined();
  if (action === 'discard') control.discard();
  else control.change(false);
  expect(control.ready).toBe(false);
  expect(control.canSet).toBe(false);
  pending.resolve(toggleSnapshot(true, 'committed'));
  await pending.promise;
  expect(control.saved).toEqual(toggleSnapshot(true, 'committed'));
  expect(control.dirty).toBe(false);
  expect(update).toHaveBeenCalledTimes(1);
});

test('a late read after disposal cannot replace a newer snapshot or rebase a draft', async (): Promise<void> => {
  const pending = Promise.withResolvers<BooleanSetting>();
  const get = vi.fn<BooleanSettingAdministration['get']>()
    .mockReturnValueOnce(pending.promise)
    .mockResolvedValueOnce(toggleSnapshot(true, 'current'));
  const update = vi.fn<BooleanSettingAdministration['update']>().mockResolvedValue(toggleSnapshot(false, 'saved'));
  const control = new PortableConnectorSettingsState({ get, update });
  const first = control.load();
  control.dispose();
  expect(get.mock.calls[0][0].aborted).toBe(true);
  await control.load();
  control.change(false);
  pending.resolve(toggleSnapshot(false, 'obsolete'));
  await first;
  await control.save();
  expect(update).toHaveBeenCalledExactlyOnceWith({ revision: 'current', operation: 'set', value: false }, expect.any(AbortSignal));
  expect(control.saved).toEqual(toggleSnapshot(false, 'saved'));
});

test('rejects edits after an invalid success response until an authoritative snapshot is loaded', async (): Promise<void> => {
  const get = vi.fn<BooleanSettingAdministration['get']>()
    .mockResolvedValueOnce(toggleSnapshot(true, 'initial'))
    .mockResolvedValueOnce({ ...toggleSnapshot(false, 'new'), canSet: false });
  const update = vi.fn<BooleanSettingAdministration['update']>().mockRejectedValue(new SchemaValidationError('inbound', []));
  const control = new PortableConnectorSettingsState({ get, update });
  await control.load();
  control.change(false);
  await control.save();
  expect(control.ready).toBe(false);
  expect(control.canRetry).toBe(true);
  await control.load();
  control.change(true);
  await control.save();
  expect(control.checked).toBe(false);
  expect(control.dirty).toBe(false);
  expect(update).toHaveBeenCalledTimes(1);
});
