import type { SkillSource, SkillSourceDefinition, SkillSourceType } from './domain/schemas.js';

export type SkillSourceDraft = Readonly<{
  name: string;
  repository_url: string;
  ref: string;
  directory: string;
  access: SkillSourceDefinition['config']['access']['type'];
  connection_id: string;
}>;

export type SkillSourceField = keyof SkillSourceDraft;
export type FieldIssues = Readonly<Partial<Record<SkillSourceField, string>>>;

export type SkillSourceIssues = { readonly kind: 'invalid'; readonly fields: FieldIssues; readonly unmapped: boolean };

export type SkillSourceFailure =
  | { readonly kind: 'signin' | 'forbidden' | 'missing' | 'conflict' | 'unavailable' }
  | SkillSourceIssues;

export type InterpretSkillSourceError = (error: unknown) => SkillSourceFailure;

export function newSkillSourceDraft(): SkillSourceDraft {
  return { name: '', repository_url: '', ref: 'main', directory: '.', access: 'public', connection_id: '' };
}

export function draftFrom(source: SkillSource): SkillSourceDraft {
  const { repository_url, ref, directory, access } = source.config;
  return {
    name: source.name, repository_url, ref, directory, access: access.type,
    connection_id: access.type === 'github_app' ? access.connection_id : ''
  };
}

export function definitionFrom(type: SkillSourceType, draft: SkillSourceDraft): SkillSourceDefinition {
  return {
    name: draft.name,
    type,
    config: {
      repository_url: draft.repository_url,
      ref: draft.ref,
      directory: draft.directory,
      access: draft.access === 'github_app'
        ? { type: 'github_app', connection_id: draft.connection_id }
        : { type: 'public' }
    }
  };
}
