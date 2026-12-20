import type { SkillSourceDescriptor } from './domain/source-types.js';

type Provider = Readonly<Omit<SkillSourceDescriptor, 'type'> & { type: string }>;
type Capabilities = Readonly<{ canCreate: boolean; canEdit: boolean; canSync: boolean; canDelete: boolean }>;

type Definition = Readonly<{ name: string; type: string; config: object }>;
type Draft = Readonly<{ name: string }>;

export interface SourceStrategy<Source extends Definition, Form extends Draft, Choice extends string> {
  readonly type: Source['type'];
  newDraft(choice: Choice): Form;
  draftFrom(source: Source): Form;
  definitionFrom(draft: Form): Source;
}

type Strategy = SourceStrategy<Definition, Draft, string>;

export class SourceStrategies<S extends readonly Strategy[]> {
  readonly #strategies: S;

  constructor(...strategies: S) {
    const types = new Set<string>();
    for (const { type } of strategies) {
      if (types.has(type)) throw new Error(`Duplicate skill source strategy: ${type}`);
      types.add(type);
    }
    this.#strategies = strategies;
  }

  capabilities(type: S[number]['type'], providers: readonly Provider[]): Capabilities {
    const provider = providers.find((entry) => entry.type === type);
    const operations = provider?.supported_operations ?? [];
    const compatible = provider?.compatibleConfiguration ?? false;
    const canSync = operations.includes('sync');
    return {
      canCreate: compatible && operations.includes('validate') && operations.includes('create') && canSync,
      canEdit: compatible && operations.includes('replace'),
      canSync,
      canDelete: operations.includes('delete')
    };
  }

  forType<T extends S[number]['type']>(type: T): Extract<S[number], { type: T }> {
    const strategy = this.#strategies.find((entry): entry is Extract<S[number], { type: T }> => entry.type === type);
    if (!strategy) throw new Error(`Unregistered skill source strategy: ${type}`);
    return strategy;
  }
}
