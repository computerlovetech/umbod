import type { SkillSource, SkillSourceDefinition } from './domain/schemas.js';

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

export type SkillSourceFailure =
  | { readonly kind: 'signin' | 'forbidden' | 'missing' | 'conflict' | 'unavailable' }
  | { readonly kind: 'invalid'; readonly fields: FieldIssues; readonly unmapped: boolean };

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

export function definitionFrom(draft: SkillSourceDraft): SkillSourceDefinition {
  return {
    name: draft.name,
    type: 'github',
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
