import type { ConnectorKind } from '#lib/admin/capability-descriptions.js';
import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
import type { ToolExposureAdapter } from '#lib/admin/tool-exposure.js';
import { connectorExposure } from '#lib/admin/tool-exposure-api.js';

export class ToolExposureSelection {
  editor = $state.raw<{ targetName: string; adapter: ToolExposureAdapter }>();

  connector = (kind: ConnectorKind, id: string, targetName: string, item: HTMLElement): void => {
    const menu = item.closest('[role="menu"]');
    menu?.parentElement?.querySelector<HTMLButtonElement>('button[aria-haspopup="menu"]')?.focus();
    const api = adminApi();
    this.editor = { targetName, adapter: connectorExposure(api.capabilities, kind, id) };
  };

  close = (): void => {
    this.editor = undefined;
  };
}
