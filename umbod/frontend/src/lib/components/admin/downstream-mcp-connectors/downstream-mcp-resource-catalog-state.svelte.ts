import type { ActivationStatuses } from '#lib/admin/capability-views.js';
import type { CapabilityActivationStatus, ResourceCatalog } from '#lib/admin/capability-catalogs.js';
import { resourceActivationKey } from '#lib/admin/capability-catalogs.js';

export class DownstreamMcpResourceCatalogState {
  resources: ResourceCatalog['resources'];
  persistedStatuses: Record<string, CapabilityActivationStatus>;
  pending = $state(false);
  changedResources = $derived.by(() =>
    this.resources
      .filter((resource) => {
        const resourceId = resource.kind === 'resource' ? resource.uri : resource.uriTemplate;
        return this.persistedStatuses[resourceActivationKey(resource.kind, resourceId)] !== resource.activationStatus;
      })
      .map((resource) => {
        const resourceId = resource.kind === 'resource' ? resource.uri : resource.uriTemplate;
        return { resourceId, kind: resource.kind, activationStatus: resource.activationStatus };
      })
  );
  dirty = $derived(this.changedResources.length > 0);
  catalog = $derived.by((): ResourceCatalog => ({
    resources: this.resources
  }));

  constructor(catalog: ResourceCatalog) {
    this.resources = $state(catalog.resources);
    this.persistedStatuses = $state(Object.fromEntries(catalog.resources.map((resource) => {
      const resourceId = resource.kind === 'resource' ? resource.uri : resource.uriTemplate;
      return [resourceActivationKey(resource.kind, resourceId), resource.activationStatus];
    })));
  }

  setResourceActivation = (resourceId: string, kind: 'resource' | 'resource_template', enabled: boolean): void => {
    if (this.pending) return;
    const activationStatus: CapabilityActivationStatus = enabled ? 'enabled' : 'disabled';
    this.resources = this.resources.map((resource) => {
      const id = resource.kind === 'resource' ? resource.uri : resource.uriTemplate;
      return resource.kind === kind && id === resourceId ? { ...resource, activationStatus } : resource;
    });
  };

  activationEnabled = (resourceId: string, kind: 'resource' | 'resource_template'): boolean => {
    const resource = this.resources.find((candidate) =>
      candidate.kind === kind &&
      (candidate.kind === 'resource' ? candidate.uri : candidate.uriTemplate) === resourceId
    );
    return (resource?.activationStatus ?? 'disabled') === 'enabled';
  };

  beginSave = (): void => {
    this.pending = true;
  };

  finishSave = (activations?: ActivationStatuses): void => {
    if (activations) {
      this.persistedStatuses = activations;
      this.resources = this.resources.map((resource) => {
        const id = resource.kind === 'resource' ? resource.uri : resource.uriTemplate;
        return { ...resource, activationStatus: activations[resourceActivationKey(resource.kind, id)] ?? resource.activationStatus };
      });
    }
    this.pending = false;
  };

  reconcileAuthoritative = (activations: ActivationStatuses): void => {
    this.persistedStatuses = activations;
  };

  activationRequestJson = (): string => JSON.stringify(this.changedResources);
}
