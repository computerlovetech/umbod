import type { PublishedSkillSource, SkillSourcePreview, SkillSourcePreviewCommand, SkillSourceSyncStatus } from './domain/sync-schemas.js';

export interface SkillSourceSync {
  getSyncStatus(id: string): Promise<SkillSourceSyncStatus>;
  preview(id: string, command: SkillSourcePreviewCommand): Promise<SkillSourcePreview>;
  publish(id: string, candidateId: string): Promise<PublishedSkillSource>;
}
