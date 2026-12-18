import type { BooleanSetting, SettingDraft } from './domain/boolean-setting';

export interface BooleanSettingAdministration {
  get(signal: AbortSignal): Promise<BooleanSetting>;
  update(draft: SettingDraft, signal: AbortSignal): Promise<BooleanSetting>;
}

export interface FilesystemSettingsAdministration {
  readonly approval: BooleanSettingAdministration;
  readonly mcp: BooleanSettingAdministration;
}
