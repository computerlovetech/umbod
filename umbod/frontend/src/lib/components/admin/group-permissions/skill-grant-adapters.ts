import type { GroupSkill, SkillGrantChange } from '#lib/admin/skill-grants/domain/schemas.js';
import type { GroupPermissionTarget, GroupTargetGrants } from '#lib/admin/permission-targets.js';
import type { PermissionTarget, PermissionTargets, TargetSkillGrantView, TargetSkillRef } from '#lib/admin/permission-targets.js';
import { matchesSnapshot } from './permission-presentation.js';
import type { SourceLabel } from './target-pickers.js';

export function skillKey(skill: TargetSkillRef): string {
  return `${skill.source_id}:${skill.name}`;
}

export type SkillSnapshot = {
  id: string;
  version: string | null;
  items: readonly GroupSkill[];
  access?: {
    enabled: boolean;
    requiresOptIn: boolean;
    direct: readonly TargetSkillRef[];
    inherited: ReadonlyMap<string, readonly string[]>;
    effective: ReadonlySet<string>;
  };
};

type SkillDraft = {
  enabled: boolean;
  direct: readonly TargetSkillRef[];
  changes: readonly SkillGrantChange[];
};

export interface SkillGrantAdapter {
  read(id: string, signal: AbortSignal): Promise<SkillSnapshot>;
  write(id: string, version: string, draft: SkillDraft, signal: AbortSignal): Promise<SkillSnapshot | void>;
  readonly refreshAfterWrite: boolean;
}

export function groupSkillAdapter(
  grants: Pick<GroupTargetGrants, 'groupSkills' | 'patchGroupSkill'>, recipient: GroupPermissionTarget
): SkillGrantAdapter {
  return {
    refreshAfterWrite: true,
    async read(id, signal): Promise<SkillSnapshot> {
      if (id !== recipient.group_id) throw new Error('Unexpected permission target');
      const result = await grants.groupSkills(recipient, signal);
      return { id: result.group_id, version: result.can_edit ? result.target.target_id : null, items: result.items };
    },
    async write(id, version, draft, signal): Promise<void> {
      if (id !== recipient.group_id || version !== recipient.target.target_id) throw new Error('Unexpected permission target');
      for (const { operation, sourceId, name } of draft.changes) {
        if (signal.aborted) return;
        await grants.patchGroupSkill(recipient, {
          operation, resource: { kind: 'skill', source_id: sourceId, name }, action: 'use'
        }, signal);
      }
    }
  };
}

export function managedSkillAdapter(
  api: Pick<PermissionTargets, 'skillGrants' | 'replaceSkillGrants'>,
  target: PermissionTarget,
  label: SourceLabel,
  requiresOptIn: boolean
): SkillGrantAdapter {
  function snapshot(view: TargetSkillGrantView): SkillSnapshot {
    if (!matchesSnapshot(view, target, requiresOptIn)) throw new Error('Unexpected permission target');
    const direct = new Set(view.direct.map(skillKey));
    const inherited = new Map<string, string[]>();
    for (const source of view.inherited) {
      const name = label(source);
      for (const skill of source.skills) {
        const key = skillKey(skill);
        inherited.set(key, [...(inherited.get(key) ?? []), name]);
      }
    }
    return {
      id: target.target_id, version: view.can_edit === true ? view.etag : null,
      items: view.items.map((skill) => ({ ...skill, granted: direct.has(skillKey(skill)) })),
      access: {
        direct: view.direct, enabled: view.enabled, requiresOptIn: view.requires_opt_in,
        inherited, effective: new Set(view.effective.map(skillKey))
      }
    };
  }
  return {
    refreshAfterWrite: false,
    async read(): Promise<SkillSnapshot> {
      return snapshot(await api.skillGrants(target));
    },
    async write(id, version, { direct, enabled, changes }): Promise<SkillSnapshot> {
      if (id !== target.target_id) throw new Error('Unexpected permission target');
      const replacement = new Map(direct.map((ref) => [skillKey(ref), ref]));
      for (const { sourceId, name, operation } of changes) {
        const ref = { source_id: sourceId, name };
        if (operation === 'grant') replacement.set(skillKey(ref), ref);
        else replacement.delete(skillKey(ref));
      }
      return snapshot(await api.replaceSkillGrants(target, {
        expected_etag: version, enabled, direct: [...replacement.values()]
      }));
    }
  };
}
