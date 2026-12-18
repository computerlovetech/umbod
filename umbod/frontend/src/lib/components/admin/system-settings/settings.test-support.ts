import type { BooleanSetting } from '#lib/admin/system-settings/domain/boolean-setting.js';

export function toggleSnapshot(value: boolean, revision: string): BooleanSetting {
  return { revision, value, source: 'admin_override', canSet: true, canReset: false };
}
