import { requestPage, type CollectionPage, type PageRequest } from '#lib/collection-page.js';
import {
  catalogueGroupSchema, catalogueGroupsSchema, createGroupSchema, groupCatalogueResponseSchema,
  groupMetadataResponseSchema, updateGroupSchema,
  type CatalogueGroup, type CreateGroup, type GroupMetadata, type UpdateGroup
} from './domain/schemas';
import type { GroupCatalogue } from './port';
import { SchemaValidationError, type Transport } from '../infrastructure/transport';

export class GroupsRoute implements GroupCatalogue {
  constructor(private readonly transport: Transport) {}
  async list(): Promise<CatalogueGroup[]> {
    const response = await this.transport.request({ method: 'GET', path: '/admin/groups', outputSchema: groupCatalogueResponseSchema });
    return response.groups;
  }
  async listPage(request: PageRequest, signal?: AbortSignal): Promise<CollectionPage<CatalogueGroup>> {
    const page = await requestPage(this.transport, '/admin/groups', catalogueGroupSchema, request, signal);
    const result = catalogueGroupsSchema.safeParse(page.items);
    if (!result.success) throw new SchemaValidationError('inbound', result.error.issues);
    return page;
  }

  create(group: CreateGroup): Promise<void> {
    return this.transport.request({ method: 'POST', path: '/admin/groups', body: group, inputSchema: createGroupSchema });
  }
  update(group: UpdateGroup): Promise<GroupMetadata> {
    return this.transport.request({
      method: 'PUT', path: '/admin/groups', body: group, inputSchema: updateGroupSchema,
      outputSchema: groupMetadataResponseSchema.refine((result): boolean => result.group_id === group.group_id)
    });
  }
}
