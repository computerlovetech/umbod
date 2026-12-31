import type { CollectionPage, PageRequest } from '#lib/collection-page.js';
import { InMemoryPages } from '#lib/collection-page.test-support.js';
import {
  catalogueGroupsSchema, createGroupSchema, groupMetadataResponseSchema, updateGroupSchema,
  type CatalogueGroup, type CreateGroup, type GroupMetadata, type UpdateGroup
} from './domain/schemas';
import type { GroupCatalogue } from './port';
import { HttpError } from '../infrastructure/transport';

export class InMemoryGroupCatalogue implements GroupCatalogue {
  private groups: CatalogueGroup[];
  constructor(groups: CatalogueGroup[] = []) {
    this.groups = catalogueGroupsSchema.parse(groups);
  }
  async list(): Promise<CatalogueGroup[]> {
    return this.groups.map((group) => ({ ...group }));
  }
  private readonly pages = new InMemoryPages();

  async listPage(request: PageRequest, signal?: AbortSignal): Promise<CollectionPage<CatalogueGroup>> {
    return this.pages.read(await this.list(), request, 'admin/groups', signal);
  }

  async create(group: CreateGroup): Promise<void> {
    const parsed = createGroupSchema.parse(group);
    if (this.groups.some((entry) => entry.group_id === parsed.group_id)) return;
    this.groups = [...this.groups, { ...parsed, instance_id: crypto.randomUUID().replaceAll('-', ''), revision: 1 }];
  }
  async update(group: UpdateGroup): Promise<GroupMetadata> {
    const parsed = updateGroupSchema.parse(group);
    const current = this.groups.find((entry) => entry.group_id === parsed.group_id);
    if (!current) throw new HttpError(404, 'Missing group', null);
    if (current.revision !== parsed.expected_revision) throw new HttpError(409, 'Stale revision', null);
    const updated = groupMetadataResponseSchema.parse({ group_id: current.group_id, label: parsed.label, description: parsed.description, revision: current.revision + 1 });
    this.groups = this.groups.map((entry) => entry === current ? { ...entry, ...updated } : entry);
    return { ...updated };
  }
}
