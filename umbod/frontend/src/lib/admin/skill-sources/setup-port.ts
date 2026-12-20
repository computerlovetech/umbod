import type { ApproveSetup, SetupStatus } from './domain/setup-schemas.js';

export interface SkillSourceSetups {
  status(id: string, signal: AbortSignal): Promise<SetupStatus>;
  approve(id: string, command: ApproveSetup, signal: AbortSignal): Promise<SetupStatus>;
  cancel(id: string, signal: AbortSignal): Promise<SetupStatus>;
}
