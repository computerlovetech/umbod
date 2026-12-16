import type { PersonalToolChanges, PersonalToolPolicy } from './domain/tools';

export interface PersonalToolAdministration {
  get(connectorId: string): Promise<PersonalToolPolicy>;
  update(connectorId: string, changes: PersonalToolChanges): Promise<PersonalToolPolicy>;
}
