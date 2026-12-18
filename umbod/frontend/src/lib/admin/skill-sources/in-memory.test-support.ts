import type { CollectionPage, PageRequest } from '#lib/collection-page.js';
import { InMemoryPages } from '#lib/collection-page.test-support.js';
import { HttpError, SchemaValidationError } from '#lib/admin/infrastructure/transport.js';
import { skillSourceDefinitionSchema, type DeleteSkillSource, type ReplaceSkillSource, type SkillSource, type SkillSourceDefinition, type SkillSourceListItem } from './domain/schemas.js';
import type { SkillSourceDescriptor } from './domain/source-types.js';
import type { SkillSources } from './port.js';

export function githubDescriptor(): SkillSourceDescriptor {
  return { type: 'github', supported_operations: ['validate', 'create', 'replace', 'delete', 'sync'], compatibleConfiguration: true };
}

export class InMemorySkillSources implements SkillSources {
  readonly #sources = new Map<string, SkillSourceListItem>();

  constructor(initial: readonly SkillSourceListItem[] = []) {
    for (const source of initial) this.#sources.set(source.id, structuredClone(source));
  }

  listTypes(): Promise<readonly SkillSourceDescriptor[]> { return Promise.resolve([githubDescriptor()]); }

  validate(definition: SkillSourceDefinition, signal: AbortSignal): Promise<void> {
    if (signal.aborted) return Promise.reject(new Error('Validation cancelled'));
    const result = skillSourceDefinitionSchema.safeParse(definition);
    return result.success ? Promise.resolve() : Promise.reject(new SchemaValidationError('outbound', result.error.issues));
  }

  list(): Promise<readonly SkillSourceListItem[]> { return Promise.resolve(structuredClone([...this.#sources.values()])); }

  private readonly pages = new InMemoryPages();

  async listPage(request: PageRequest, signal?: AbortSignal): Promise<CollectionPage<SkillSourceListItem>> {
    return this.pages.read(await this.list(), request, 'admin/skill-sources', signal);
  }

  get(id: string): Promise<SkillSource> {
    const source = this.#sources.get(id);
    if (!source) return Promise.reject(missingSource());
    if (source.type !== 'github') return Promise.reject(new Error('Unsupported source'));
    return Promise.resolve(structuredClone(source));
  }

  create(definition: SkillSourceDefinition): Promise<SkillSource> {
    return Promise.resolve(this.#store(crypto.randomUUID(), 1, definition));
  }

  async replace(id: string, command: ReplaceSkillSource): Promise<SkillSource> {
    const { configuration_version, name, type, config } = await this.get(id);
    const { expected_configuration_version, ...definition } = command;
    if (expected_configuration_version !== configuration_version) {
      throw new HttpError(409, 'Conflict', { detail: { code: 'skill_source_version_conflict', current_configuration_version: configuration_version } });
    }
    const same = JSON.stringify({ ...definition, name: definition.name.trim() }) === JSON.stringify({ name, type, config });
    return this.#store(id, same ? configuration_version : configuration_version + 1, definition);
  }

  delete(id: string, command: DeleteSkillSource): Promise<void> {
    const source = this.#sources.get(id);
    if (!source) return Promise.reject(missingSource());
    if (source.configuration_version !== command.expected_configuration_version) {
      return Promise.reject(new HttpError(409, 'Conflict', { detail: { code: 'skill_source_version_conflict', current_configuration_version: source.configuration_version } }));
    }
    this.#sources.delete(id);
    return Promise.resolve();
  }

  #store(id: string, revision: number, definition: SkillSourceDefinition): SkillSource {
    const source = structuredClone({ ...definition, name: definition.name.trim(), id, configuration_version: revision });
    this.#sources.set(id, source);
    return structuredClone(source);
  }
}

function missingSource(): HttpError {
  return new HttpError(404, 'Not found', { detail: { code: 'skill_source_not_found' } });
}

export function storedSkillSource(): SkillSource {
  return {
    id: '00000000-0000-4000-8000-000000000001', configuration_version: 1,
    name: 'Team skills', type: 'github',
    config: { repository_url: 'https://github.com/team/skills', ref: 'main', directory: '.', access: { type: 'public' } }
  };
}

export function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void; reject: (error: unknown) => void } {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((accept, fail): void => { resolve = accept; reject = fail; });
  return { promise, resolve, reject };
}
