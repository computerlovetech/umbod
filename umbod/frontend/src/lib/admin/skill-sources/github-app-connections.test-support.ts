import type { CreateGitHubAppConnection, GitHubAppConnection } from './domain/github-app-connection-schemas.js';
import type { GitHubAppConnections } from './github-app-connections-port.js';

export const storedGitHubAppConnection: GitHubAppConnection = {
  id: '258c172e-466c-4185-b0a2-3f9854c13354',
  name: 'Team GitHub App',
  repository_url: 'https://github.com/team/skills',
  repository_id: 10,
  app_id: 20,
  installation_id: 30
};

export class InMemoryGitHubAppConnections implements GitHubAppConnections {
  constructor(private items: readonly GitHubAppConnection[]) {}

  list(): Promise<readonly GitHubAppConnection[]> {
    return Promise.resolve(this.items);
  }

  create({ name, repository_url, repository_id, app_id, installation_id }: CreateGitHubAppConnection): Promise<GitHubAppConnection> {
    const connection = { id: storedGitHubAppConnection.id, name, repository_url, repository_id, app_id, installation_id };
    this.items = [...this.items, connection];
    return Promise.resolve(connection);
  }

  rotateKey(): Promise<void> {
    return Promise.resolve();
  }
}
