import { HttpError } from '../infrastructure/transport.js';
import type { SkillGrantChange } from './domain/schemas.js';
import type { GroupSkillCatalogue, GroupSkillGrants, SkillGrantResult } from './port.js';

export class InMemorySkillGrants implements GroupSkillGrants {
  private readonly groups: Map<string, GroupSkillCatalogue>;

  constructor(catalogues: readonly GroupSkillCatalogue[]) {
    this.groups = new Map(catalogues.map((catalogue) => [catalogue.group_id, catalogue]));
  }

  listForGroup(groupId: string, signal: AbortSignal): Promise<GroupSkillCatalogue> {
    signal.throwIfAborted();
    const catalogue = this.groups.get(groupId);
    return catalogue ? Promise.resolve(catalogue) : Promise.reject(new HttpError(404, 'Not Found', null));
  }

  change(groupId: string, groupInstance: string, change: SkillGrantChange, signal: AbortSignal): Promise<SkillGrantResult> {
    signal.throwIfAborted();
    const catalogue = this.groups.get(groupId);
    if (!catalogue || catalogue.groupInstance !== groupInstance) return Promise.resolve('group_instance_changed');
    if (!catalogue.items.some((skill) => skill.source_id === change.sourceId && skill.name === change.name)) {
      return Promise.reject(new HttpError(404, 'Not Found', { detail: { code: 'skill_not_published' } }));
    }
    const items = catalogue.items.map((skill) => skill.source_id === change.sourceId && skill.name === change.name
      ? { ...skill, granted: change.operation === 'grant' } : skill);
    this.groups.set(groupId, { ...catalogue, items });
    return Promise.resolve('applied');
  }
}
