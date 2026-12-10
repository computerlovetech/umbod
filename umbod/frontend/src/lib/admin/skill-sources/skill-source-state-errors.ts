import { z } from 'zod';
import { AuthenticationRequiredError, HttpError, SchemaValidationError } from '#lib/admin/infrastructure/transport.js';
import type { RepositoryCheckCode, RepositoryCheckFailure, SkillSourceFailure, SkillSourceField } from './skill-source-state-model.js';

const detailSchema = z.object({
  detail: z.object({ code: z.string(), issues: z.array(z.object({ path: z.string() })).optional() })
});

const fieldsByPath: Readonly<Partial<Record<string, SkillSourceField>>> = {
  name: 'name',
  'config.repository_url': 'repository_url',
  'config.ref': 'ref',
  'config.directory': 'directory',
  'config.access': 'access',
  'config.access.type': 'access',
  'config.access.connection_id': 'connection_id'
};

const messages: Readonly<Record<SkillSourceField, string>> = {
  name: 'Enter a name between 1 and 120 characters.',
  repository_url: 'Enter an HTTPS GitHub repository URL without .git.',
  ref: 'Enter a valid Git branch, tag, or commit.',
  directory: 'Enter a repository-relative directory, or . for the root.',
  access: 'Choose Public or GitHub App access.',
  connection_id: 'Choose a GitHub App connection.'
};

export const repositoryAccessMessages = {
  access_denied: 'Could not access the GitHub repository. Verify the URL and confirm that the repository is public or that the configured GitHub App connection has access.',
  unsupported_access: 'This GitHub access mode is not available on this Umbod server. Check the source configuration or contact your administrator.',
  connection_not_configured: 'This GitHub App connection is not configured. Choose a saved connection or create one in GitHub App connections.',
  github_app_connection_not_found: 'This GitHub App connection no longer exists. Choose another connection.'
} as const;

const repositoryChecks: Readonly<Record<RepositoryCheckCode, readonly [status: number, message: string]>> = {
  access_denied: [422, repositoryAccessMessages.access_denied],
  ref_not_found: [422, 'Git ref not found. Enter an existing branch, tag, or commit.'],
  directory_not_found: [422, 'Directory not found at this ref. Enter an existing directory, or use . for the repository root.'],
  unsupported_access: [422, repositoryAccessMessages.unsupported_access],
  connection_not_configured: [422, repositoryAccessMessages.connection_not_configured],
  github_app_connection_not_found: [404, repositoryAccessMessages.github_app_connection_not_found],
  source_limit_exceeded: [422, 'The repository exceeds the current sync limits. Use a smaller repository or a ref with fewer files.'],
  source_unavailable: [502, 'The repository could not be reached. Check the URL and try again.'],
  upstream_rate_limited: [503, 'GitHub rate limited the repository check. Wait a few minutes and try again.'],
  upstream_timed_out: [504, 'The repository check timed out. Try again.']
};

function isRepositoryCheckCode(code: string): code is RepositoryCheckCode {
  return Object.hasOwn(repositoryChecks, code);
}

function repositoryFailure(status: number, code: string): RepositoryCheckFailure | undefined {
  if (!isRepositoryCheckCode(code)) return undefined;
  const [expectedStatus, message] = repositoryChecks[code];
  return status === expectedStatus ? { kind: 'repository', code, message } : undefined;
}

function invalid(paths: readonly string[]): SkillSourceFailure {
  const fields: Partial<Record<SkillSourceField, string>> = {};
  let unmapped = paths.length === 0;
  for (const path of paths) {
    const normalized = path.split('.').filter((part) => !['body', 'github', 'github_app', 'public'].includes(part)).join('.');
    const field = Object.hasOwn(fieldsByPath, normalized) ? fieldsByPath[normalized] : undefined;
    if (field) fields[field] = messages[field];
    else unmapped = true;
  }
  return { kind: 'invalid', fields, unmapped };
}

export function interpretSkillSourceError(error: unknown): SkillSourceFailure {
  if (error instanceof AuthenticationRequiredError) return { kind: 'signin' };
  if (error instanceof SchemaValidationError && error.direction === 'outbound') {
    return invalid(error.issues.map((issue) => issue.path.join('.')));
  }
  if (!(error instanceof HttpError)) return { kind: 'unavailable' };
  if (error.status === 401) return { kind: 'signin' };
  if (error.status === 403) return { kind: 'forbidden' };
  const detail = detailSchema.safeParse(error.body).data?.detail;
  if (error.status === 404 && detail?.code === 'skill_source_not_found') return { kind: 'missing' };
  if (error.status === 409 && detail?.code === 'skill_source_version_conflict') return { kind: 'conflict' };
  if (error.status === 422 && detail?.code === 'validation_error') return invalid(detail.issues?.map((issue) => issue.path) ?? []);
  return (detail && repositoryFailure(error.status, detail.code)) ?? { kind: 'unavailable' };
}
