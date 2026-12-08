import type { ReplaceSkillSource, SkillSource, SkillSourceDefinition } from './domain/schemas';

export interface SkillSources {
  listTypes(): Promise<readonly 'github'[]>;
  list(): Promise<readonly SkillSource[]>;
  get(id: string): Promise<SkillSource>;
  create(definition: SkillSourceDefinition): Promise<SkillSource>;
  replace(id: string, command: ReplaceSkillSource): Promise<SkillSource>;
}
