import type { CollectionPage, PageRequest } from '#lib/collection-page.js';
import type { CatalogueGroup, CreateGroup, UpdateGroup } from './domain/schemas';

export interface GroupCatalogue {
  list(): Promise<CatalogueGroup[]>;
  listPage(request: PageRequest, signal?: AbortSignal): Promise<CollectionPage<CatalogueGroup>>;
  create(group: CreateGroup): Promise<void>;
  update(group: UpdateGroup): Promise<CatalogueGroup>;
  register(groupId: string): Promise<void>;
  delete(groupId: string): Promise<void>;
}
