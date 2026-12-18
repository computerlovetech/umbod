import type { CollectionPage, PageRequest } from '#lib/collection-page.js';
import type { DeleteSkillSource, ReplaceSkillSource, SkillSource, SkillSourceDefinition, SkillSourceListItem } from './domain/schemas';
import type { SkillSourceDescriptor } from './domain/source-types.js';

export interface SkillSources {
  listTypes(): Promise<readonly SkillSourceDescriptor[]>;
  validate(definition: SkillSourceDefinition, signal: AbortSignal): Promise<void>;
  list(signal?: AbortSignal): Promise<readonly SkillSourceListItem[]>;
  listPage(request: PageRequest, signal?: AbortSignal): Promise<CollectionPage<SkillSourceListItem>>;
  get(id: string): Promise<SkillSource>;
  create(definition: SkillSourceDefinition): Promise<SkillSource>;
  replace(id: string, command: ReplaceSkillSource): Promise<SkillSource>;
  delete(id: string, command: DeleteSkillSource): Promise<void>;
}
