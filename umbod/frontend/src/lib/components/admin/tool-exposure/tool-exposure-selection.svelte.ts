import type { ConnectorKind } from '#lib/admin/capability-descriptions.js';
import type { GroupCatalogue } from '#lib/admin/groups/port.js';
import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
import type { ToolExposureAdapter } from '#lib/admin/tool-exposure.js';
import { connectorExposure } from '#lib/admin/tool-exposure-api.js';

export class ToolExposureSelection {
  editor = $state.raw<{ targetName: string; adapter: ToolExposureAdapter; groups: Pick<GroupCatalogue, 'list'> }>();

  connector = (kind: ConnectorKind, id: string, targetName: string, item: HTMLElement): void => {
    const menu = item.closest('[role="menu"]');
    menu?.parentElement?.querySelector<HTMLButtonElement>('button[aria-haspopup="menu"]')?.focus();
    const api = adminApi();
    this.editor = { targetName, adapter: connectorExposure(api.capabilities, kind, id), groups: api.groups };
  };

  internal = (provider: 'filesystem' | 'agent-diagnostics'): void => {
    const api = adminApi();
    const adapter = provider === 'filesystem' ? api.filesystemExposure : api.diagnosticsExposure;
    const targetName = provider === 'filesystem' ? 'Filesystem' : 'Agent diagnostics';
    this.editor = { targetName, adapter, groups: api.groups };
  };

  close = (): void => {
    this.editor = undefined;
  };
}
