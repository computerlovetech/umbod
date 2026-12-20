import { githubSourceStrategy, type GitHubAccess, type GitHubDraft } from './github-source-strategy.js';
import { SourceStrategies } from './source-strategy.js';

export type { SourceConnection } from './github-source-strategy.js';

export const sourceStrategies = new SourceStrategies(githubSourceStrategy);
export const wizardSourceType = githubSourceStrategy.type;
export type SkillSourceAccess = GitHubAccess;
export type SkillSourceDraft = GitHubDraft;

export type SkillSourceField = keyof SkillSourceDraft;
export type EditableSkillSourceField = Exclude<SkillSourceField, 'access'>;
type FieldIssues = Readonly<Partial<Record<SkillSourceField, string>>>;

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
