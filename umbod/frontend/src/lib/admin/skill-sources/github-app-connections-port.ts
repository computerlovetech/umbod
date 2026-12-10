import type { CreateGitHubAppConnection, GitHubAppConnection, GitHubAppConnectionKey } from './domain/github-app-connection-schemas.js';

export interface GitHubAppConnections {
  list(signal: AbortSignal): Promise<readonly GitHubAppConnection[]>;
  create(connection: CreateGitHubAppConnection, signal: AbortSignal): Promise<GitHubAppConnection>;
  rotateKey(id: string, key: GitHubAppConnectionKey, signal: AbortSignal): Promise<void>;
}
