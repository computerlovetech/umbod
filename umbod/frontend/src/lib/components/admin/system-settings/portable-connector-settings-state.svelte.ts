import type { BooleanSettingAdministration } from '#lib/admin/system-settings/boolean-setting-port.js';
import { BooleanSettingState } from './boolean-setting-state.svelte';

export class PortableConnectorSettingsState extends BooleanSettingState {
  constructor(settings: BooleanSettingAdministration) {
    super(settings, {
      read: 'Could not load portable connector settings.',
      write: 'Could not confirm that your changes were saved. Try again.',
      access: 'Administration access is no longer available. Reload or sign in again.',
      conflict: 'Portable connector settings changed. Reload and make your change again.'
    });
  }
}
