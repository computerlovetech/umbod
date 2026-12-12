import type { FilesystemMcpSettings, FilesystemMcpSettingsPatch, FilesystemSettings, FilesystemSettingsPatch } from './domain/filesystem-settings';

export interface FilesystemSettingsAdministration {
  get(signal: AbortSignal): Promise<FilesystemSettings>;
  update(body: FilesystemSettingsPatch, signal: AbortSignal): Promise<FilesystemSettings>;
  getMcp(signal: AbortSignal): Promise<FilesystemMcpSettings>;
  updateMcp(body: FilesystemMcpSettingsPatch, signal: AbortSignal): Promise<FilesystemMcpSettings>;
}
