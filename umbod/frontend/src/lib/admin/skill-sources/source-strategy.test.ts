import { describe, expect, it } from 'vitest';
import { githubSourceStrategy } from './github-source-strategy.js';
import { githubDescriptor } from './in-memory.test-support.js';
import { sourceStrategies, wizardSourceType } from './skill-source-state-model.js';
import { SourceStrategies, type SourceStrategy } from './source-strategy.js';

type Bundle = { type: 'bundle'; name: string; config: { version: number } };
type BundleDraft = { name: string; versionText: string };

const bundle: SourceStrategy<Bundle, BundleDraft, 'latest'> = {
  type: 'bundle',
  newDraft(): BundleDraft {
    return { name: '', versionText: '1' };
  },
  draftFrom(source: Bundle): BundleDraft {
    return { name: source.name, versionText: String(source.config.version) };
  },
  definitionFrom(draft: BundleDraft): Bundle {
    return { type: 'bundle', name: draft.name, config: { version: Number(draft.versionText) } };
  }
};

describe('Source editor strategies', (): void => {
  it('selects a distinct typed configuration without enabling it in production', (): void => {
    const strategies = new SourceStrategies(githubSourceStrategy, bundle);
    const strategy = strategies.forType('bundle');
    const draft = strategy.newDraft('latest');
    expect(draft).toEqual({ name: '', versionText: '1' });
    const updated = { ...draft, name: 'Local skills', versionText: '42' };
    const definition = strategy.definitionFrom(updated);
    expect(definition).toEqual({ type: 'bundle', name: 'Local skills', config: { version: 42 } });
    expect(strategy.draftFrom(definition)).toEqual(updated);
    expect(strategies.forType('github').newDraft('public').ref).toBe('main');
    expect(sourceStrategies.capabilities(wizardSourceType, [{ ...githubDescriptor(), type: 'bundle' }]).canCreate).toBe(false);
  });

  it.each([true, false])('binds actions by source type when bundle comes first: %s', (bundleFirst): void => {
    const strategies = new SourceStrategies(githubSourceStrategy, bundle);
    const github = githubDescriptor();
    const local = { ...github, type: 'bundle', supported_operations: ['delete'] as const };
    const providers = bundleFirst ? [local, github] : [github, local];
    expect(strategies.capabilities('github', providers)).toEqual({
      canCreate: true, canEdit: true, canSync: true, canDelete: true
    });
    expect(strategies.capabilities('bundle', providers)).toEqual({
      canCreate: false, canEdit: false, canSync: false, canDelete: true
    });
  });

  it('rejects duplicate source types at registration', (): void => {
    expect(() => new SourceStrategies(bundle, githubSourceStrategy, { ...bundle }))
      .toThrow('Duplicate skill source strategy: bundle');
  });
});
