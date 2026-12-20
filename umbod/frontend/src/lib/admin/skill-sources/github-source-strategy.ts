import type { GitHubAppConnection } from './domain/github-app-connection-schemas.js';
import { repositoryIdentity, type SkillSourceDefinition } from './domain/schemas.js';
import type { SourceStrategy } from './source-strategy.js';

export type GitHubAccess = SkillSourceDefinition['config']['access']['type'];

export type GitHubDraft = Readonly<{
  name: string;
  repository_url: string;
  ref: string;
  directory: string;
  access: GitHubAccess;
  connection_id: string;
}>;

export type SourceConnection = Pick<GitHubAppConnection, 'id' | 'repository_url'>;
type EditableField = Exclude<keyof GitHubDraft, 'access'>;

class GitHubSourceStrategy implements SourceStrategy<SkillSourceDefinition, GitHubDraft, GitHubAccess> {
  readonly type = 'github';

  newDraft(access: GitHubAccess): GitHubDraft {
    return { name: '', repository_url: '', ref: 'main', directory: '.', access, connection_id: '' };
  }

  draftFrom(source: SkillSourceDefinition): GitHubDraft {
    const { repository_url, ref, directory, access } = source.config;
    return {
      name: source.name, repository_url, ref, directory, access: access.type,
      connection_id: access.type === 'github_app' ? access.connection_id : ''
    };
  }

  definitionFrom(draft: GitHubDraft): SkillSourceDefinition {
    return {
      name: draft.name,
      type: this.type,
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

  needsConnection(draft: GitHubDraft): boolean {
    return draft.access === 'github_app';
  }

  withoutConnection(draft: GitHubDraft): GitHubDraft {
    return { ...draft, connection_id: '', repository_url: '' };
  }

  change(draft: GitHubDraft, field: EditableField, value: string, setup: boolean): GitHubDraft {
    if (setup && (field === 'connection_id' || (field === 'repository_url' && this.needsConnection(draft)))) return draft;
    if (field === 'repository_url' && repositoryIdentity(value) !== repositoryIdentity(draft.repository_url)) {
      return { ...draft, repository_url: value, connection_id: '' };
    }
    return { ...draft, [field]: value };
  }

  changeAccess(draft: GitHubDraft, access: string): GitHubDraft {
    if ((access !== 'public' && access !== 'github_app') || draft.access === access) return draft;
    return { ...draft, access };
  }

  connectionEdits(draft: GitHubDraft, connection: SourceConnection): readonly [EditableField, string][] {
    if (!this.needsConnection(draft)) return [];
    const repository = repositoryIdentity(draft.repository_url);
    if (repository && repository !== repositoryIdentity(connection.repository_url)) return [];
    if (repository) return [['connection_id', connection.id]];
    return [['repository_url', connection.repository_url], ['connection_id', connection.id]];
  }

  matchesConnection(draft: GitHubDraft, connection: SourceConnection): boolean {
    return draft.connection_id === connection.id;
  }

  withSetupConnection(draft: GitHubDraft, connection: SourceConnection): GitHubDraft {
    if (this.matchesConnection(draft, connection) && draft.repository_url === connection.repository_url) return draft;
    return { ...draft, repository_url: connection.repository_url, connection_id: connection.id };
  }
}

export const githubSourceStrategy = new GitHubSourceStrategy();
