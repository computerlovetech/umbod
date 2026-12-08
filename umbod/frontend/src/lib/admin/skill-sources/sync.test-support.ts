import { skillSourceIdSchema } from './domain/schemas.js';
import {
  skillSourceCandidateIdSchema, skillSourcePreviewCommandSchema,
  type PublishedSkillSource, type SkillSourcePreview, type SkillSourcePreviewCommand, type SkillSourceSyncStatus
} from './domain/sync-schemas.js';
import type { SkillSourceSync } from './sync-port.js';

export const previewCandidate: SkillSourcePreview = {
  candidate_id: '06847680-8200-4b6a-9ffe-6b40b4cfe374',
  configuration_version: 1,
  publication_version: 0,
  commit_id: '0123456789abcdef0123456789abcdef01234567',
  checked_at: '2026-07-14T12:34:56Z',
  skill_count: 1,
  diff: { added: ['first'], changed: [], removed: [] }
};

export class InMemorySkillSourceSync implements SkillSourceSync {
  status: SkillSourceSyncStatus = { configuration_version: 1, published: { kind: 'unpublished' } };
  candidate: SkillSourcePreview = previewCandidate;

  async getSyncStatus(id: string): Promise<SkillSourceSyncStatus> {
    await skillSourceIdSchema.parseAsync(id);
    return this.status;
  }

  async preview(id: string, command: SkillSourcePreviewCommand): Promise<SkillSourcePreview> {
    await skillSourceIdSchema.parseAsync(id);
    skillSourcePreviewCommandSchema.parse(command);
    return this.candidate;
  }

  async publish(id: string, candidateId: string): Promise<PublishedSkillSource> {
    await skillSourceIdSchema.parseAsync(id);
    skillSourceCandidateIdSchema.parse(candidateId);
    const { configuration_version, publication_version, commit_id, skill_count } = this.candidate;
    const published: PublishedSkillSource = { kind: 'published', configuration_version, publication_version: publication_version + 1, commit_id, skill_count };
    this.status = { ...this.status, published };
    return published;
  }
}
