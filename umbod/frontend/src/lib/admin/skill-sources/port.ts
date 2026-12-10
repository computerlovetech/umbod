import type { DeleteSkillSource, ReplaceSkillSource, SkillSource, SkillSourceDefinition, SkillSourceType } from './domain/schemas';

export interface SkillSources {
  listTypes(): Promise<readonly SkillSourceType[]>;
  validate(definition: SkillSourceDefinition, signal: AbortSignal): Promise<void>;
  list(signal?: AbortSignal): Promise<readonly SkillSource[]>;
  get(id: string): Promise<SkillSource>;
  create(definition: SkillSourceDefinition): Promise<SkillSource>;
  replace(id: string, command: ReplaceSkillSource): Promise<SkillSource>;
  delete(id: string, command: DeleteSkillSource): Promise<void>;
}
