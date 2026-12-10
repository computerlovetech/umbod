import type { SkillSource, SkillSourceDefinition, SkillSourceType } from './domain/schemas.js';

export type SkillSourceAccess = SkillSourceDefinition['config']['access']['type'];

export type SkillSourceDraft = Readonly<{
  name: string;
  repository_url: string;
  ref: string;
  directory: string;
  access: SkillSourceAccess;
  connection_id: string;
}>;

export type SkillSourceField = keyof SkillSourceDraft;
export type EditableSkillSourceField = Exclude<SkillSourceField, 'access'>;
export type FieldIssues = Readonly<Partial<Record<SkillSourceField, string>>>;

export type SkillSourceIssues = { readonly kind: 'invalid'; readonly fields: FieldIssues; readonly unmapped: boolean };

export type RepositoryCheckCode =
  | 'access_denied' | 'ref_not_found' | 'directory_not_found' | 'unsupported_access' | 'source_limit_exceeded'
  | 'source_unavailable' | 'upstream_rate_limited' | 'upstream_timed_out'
  | 'connection_not_configured' | 'github_app_connection_not_found';

export type RepositoryCheckFailure = Readonly<{
  kind: 'repository';
  code: RepositoryCheckCode;
  message: string;
}>;

export type SkillSourceFailure =
  | { readonly kind: 'signin' | 'forbidden' | 'missing' | 'conflict' | 'unavailable' }
  | SkillSourceIssues
  | RepositoryCheckFailure;

export type InterpretSkillSourceError = (error: unknown) => SkillSourceFailure;

export function newSkillSourceDraft(access: SkillSourceAccess): SkillSourceDraft {
  return { name: '', repository_url: '', ref: 'main', directory: '.', access, connection_id: '' };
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
