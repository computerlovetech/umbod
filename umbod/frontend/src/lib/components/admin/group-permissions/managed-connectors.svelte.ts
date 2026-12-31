import { fromWireCapability, toWireCapability } from '#lib/admin/connector-grants.js';
import type { PermissionTarget, PermissionTargets, TargetConnectorGrantView } from '#lib/admin/permission-targets.js';
import type { ConnectorPermissionTarget } from '#lib/admin/group-permissions.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { ConnectorEditor } from './connector-editor.svelte';
import type { GroupPermissionsLoader } from './group-permissions-loader';
import type { SourceLabel } from './target-pickers.js';

function exact(value: string): boolean {
  return value.trim().length > 0 && !value.includes('*');
}

function sharedTargets(targets: ConnectorPermissionTarget[]): ConnectorPermissionTarget[] {
  return targets.filter((item) => !item.personal && exact(item.id)).map((item) => ({
    ...item, capabilities: item.capabilities.filter(({ key }) => exact(key))
  })).filter((item) => item.capabilities.length);
}

export class ManagedConnectors extends ConnectorEditor {
  readonly group = null;
  private revision = 0;

  constructor(
    private readonly recipient: PermissionTarget,
    private readonly label: SourceLabel,
    private readonly api: Pick<PermissionTargets, 'connectorGrants' | 'replaceConnectorGrants'>,
    private readonly loader: Pick<GroupPermissionsLoader, 'loadConnectorInventory'>
  ) {
    super();
  }

  retrySelection = async (): Promise<void> => {
    if (this.disposed || this.saving || this.editorStatus === 'loading' || (this.editorStatus === 'ready' && !this.conflict)) return;
    this.editorStatus = 'loading';
    this.editorError = null;
    try {
      const [view, inventory] = await Promise.all([
        this.api.connectorGrants(this.recipient), this.loader.loadConnectorInventory()
      ]);
      if (this.disposed) return;
      this.connectors = sharedTargets(inventory.targets);
      this.accept(view);
    } catch (error) {
      if (this.disposed) return;
      this.editorStatus = 'failed';
      this.editorError = error instanceof HttpError && error.status === 409
        ? 'Check memberships before editing permissions.' : 'Connector permissions could not be loaded.';
    }
  };

  private accept(view: TargetConnectorGrantView): boolean {
    if (view.target.kind !== this.recipient.kind || view.target.target_id !== this.recipient.target_id) {
      this.editorStatus = 'failed';
      this.editorError = 'This permission target is unavailable.';
      return false;
    }
    this.revision = view.revision;
    this.acceptCapabilities(view.direct.map(fromWireCapability), view.inherited.map((source) => ({
      label: this.label(source), capabilities: source.capabilities.map(fromWireCapability)
    })));
    this.conflict = false;
    this.clearSaveFeedback();
    this.editorStatus = 'ready';
    return true;
  }

  protected async persist(): Promise<boolean> {
    try {
      const view = await this.api.replaceConnectorGrants(this.recipient, {
        expected_revision: this.revision, direct: this.capabilities.map(toWireCapability)
      });
      return !this.disposed && this.accept(view);
    } catch (error) {
      if (!this.disposed && error instanceof HttpError && error.status === 409) this.conflict = true;
      throw error;
    }
  }
}
