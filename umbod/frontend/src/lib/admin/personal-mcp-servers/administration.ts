import type { PersonalPolicyReplace, PersonalServerCreate } from './domain/schemas';
import type { PersonalOverview, PersonalSaveResult, SetupRequest } from './domain/setup';

export interface PersonalServerAdministration {
  get(id: string): Promise<PersonalOverview>;
  check(id: string, input: SetupRequest): Promise<PersonalOverview>;
  create(input: PersonalServerCreate, setupId?: string): Promise<PersonalSaveResult>;
  replacePolicy(id: string, input: PersonalPolicyReplace): Promise<PersonalSaveResult>;
}
