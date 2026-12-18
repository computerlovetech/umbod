import { requestPage, type CollectionPage, type PageRequest } from '#lib/collection-page.js';
import { SchemaValidationError, type Transport } from '../infrastructure/transport';
import {
  deleteSkillSourceSchema,
  replaceSkillSourceSchema,
  skillSourceDefinitionSchema,
  skillSourceIdSchema,
  skillSourceListItem,
  skillSourceListSchema,
  skillSourceSchema,
  skillSourceValidationSchema,
  type DeleteSkillSource,
  type SkillSourceListItem,
  type ReplaceSkillSource,
  type SkillSource,
  type SkillSourceDefinition
} from './domain/schemas';
import {
  publishedSkillSourceSchema, skillSourceCandidateIdSchema, skillSourcePreviewCommandSchema,
  skillSourcePreviewSchema, skillSourceSyncStatusSchema,
  type PublishedSkillSource, type SkillSourcePreview, type SkillSourcePreviewCommand, type SkillSourceSyncStatus
} from './domain/sync-schemas.js';
import { skillSourceTypesSchema, type SkillSourceDescriptor } from './domain/source-types.js';
import type { SkillSources } from './port';
import type { SkillSourceSync } from './sync-port.js';

const sourcesPath = '/admin/skill-sources';

function sourcePath(id: string): string {
  const parsed = skillSourceIdSchema.safeParse(id);
  if (!parsed.success) throw new SchemaValidationError('outbound', parsed.error.issues);
  return `${sourcesPath}/${parsed.data}`;
}

export class SkillSourcesRoute implements SkillSources, SkillSourceSync {
  constructor(private readonly transport: Transport) {}

  async listTypes(): Promise<readonly SkillSourceDescriptor[]> {
    const response = await this.transport.request({
      method: 'GET', path: '/admin/skill-source-types', outputSchema: skillSourceTypesSchema
    });
    return response.items;
  }

  async list(signal?: AbortSignal): Promise<readonly SkillSourceListItem[]> {
    const response = await this.transport.request({
      method: 'GET', path: sourcesPath, outputSchema: skillSourceListSchema, signal
    });
    return response.items;
  }

  listPage(request: PageRequest, signal?: AbortSignal): Promise<CollectionPage<SkillSourceListItem>> {
    return requestPage(this.transport, sourcesPath, skillSourceListItem, request, signal);
  }

  async get(id: string): Promise<SkillSource> {
    return this.transport.request({ method: 'GET', path: sourcePath(id), outputSchema: skillSourceSchema });
  }

  async validate(definition: SkillSourceDefinition, signal: AbortSignal): Promise<void> {
    await this.transport.request({
      method: 'POST', path: `${sourcesPath}/validate`,
      requestBody: { kind: 'json', schema: skillSourceDefinitionSchema, value: definition },
      outputSchema: skillSourceValidationSchema, expectedStatus: 200, signal
    });
  }

  create(definition: SkillSourceDefinition): Promise<SkillSource> {
    return this.transport.request({
      method: 'POST',
      path: sourcesPath,
      requestBody: { kind: 'json', schema: skillSourceDefinitionSchema, value: definition },
      outputSchema: skillSourceSchema,
      expectedStatus: 201
    });
  }

  async getSyncStatus(id: string): Promise<SkillSourceSyncStatus> {
    return this.transport.request({ method: 'GET', path: `${sourcePath(id)}/sync`, outputSchema: skillSourceSyncStatusSchema });
  }

  async preview(id: string, command: SkillSourcePreviewCommand): Promise<SkillSourcePreview> {
    return this.transport.request({
      method: 'POST', path: `${sourcePath(id)}/sync/previews`,
      requestBody: { kind: 'json', schema: skillSourcePreviewCommandSchema, value: command },
      outputSchema: skillSourcePreviewSchema, expectedStatus: 200
    });
  }

  async publish(id: string, candidateId: string): Promise<PublishedSkillSource> {
    const candidate = skillSourceCandidateIdSchema.safeParse(candidateId);
    if (!candidate.success) throw new SchemaValidationError('outbound', candidate.error.issues);
    return this.transport.request({
      method: 'POST', path: `${sourcePath(id)}/sync/previews/${candidate.data}/publish`,
      requestBody: { kind: 'absent' }, outputSchema: publishedSkillSourceSchema, expectedStatus: 200
    });
  }

  async delete(id: string, command: DeleteSkillSource): Promise<void> {
    const query = deleteSkillSourceSchema.safeParse(command);
    if (!query.success) throw new SchemaValidationError('outbound', query.error.issues);
    const params = new URLSearchParams({ expected_configuration_version: String(query.data.expected_configuration_version) });
    await this.transport.request<void>({ method: 'DELETE', path: `${sourcePath(id)}?${params}`, expectedStatus: 204 });
  }

  async replace(id: string, command: ReplaceSkillSource): Promise<SkillSource> {
    return this.transport.request({
      method: 'PUT',
      path: sourcePath(id),
      requestBody: { kind: 'json', schema: replaceSkillSourceSchema, value: command },
      outputSchema: skillSourceSchema
    });
  }
}
