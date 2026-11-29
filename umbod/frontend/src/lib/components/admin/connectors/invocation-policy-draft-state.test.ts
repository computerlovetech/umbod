import { describe, expect, it } from 'vitest';
import { InvocationPolicyDraftState } from './invocation-policy-draft-state.svelte.js';

const first = { tool_id: 'first', mode: 'direct', revision: 1 } as const;
const second = { tool_id: 'second', mode: 'direct', revision: 2 } as const;

describe('Invocation policy drafts', () => {
  it('keeps the chosen mode after a conflict and uses the refreshed revision on the next save', (): void => {
    const state = new InvocationPolicyDraftState([first, second]);
    state.setMode('first', 'ask');
    state.setMode('second', 'ask');

    state.rebase([{ ...first, revision: 4 }, { ...second, mode: 'ask', revision: 3 }]);
    state.recordConflicts([{ tool_id: 'first', expected_revision: 1, current_mode: 'ask', current_revision: 3 }]);

    expect(state.mode('first')).toBe('ask');
    expect(state.hasConflict('first')).toBe(true);
    expect(state.hasConflict('second')).toBe(false);
    expect(JSON.parse(state.requestJson)).toEqual({ tools: [{ tool_id: 'first', mode: 'ask', expected_revision: 4 }] });

    state.accept([{ ...first, mode: 'ask', revision: 5 }]);
    expect(state.changes).toEqual([]);
    expect(state.hasConflict('first')).toBe(false);
  });

  it('keeps changes for tools that were not acknowledged and drops drafts for removed tools', (): void => {
    const state = new InvocationPolicyDraftState([first, second]);
    state.setMode('first', 'ask');
    state.setMode('second', 'ask');
    state.accept([{ ...first, mode: 'ask', revision: 2 }]);
    expect(state.changes).toEqual([{ tool_id: 'second', mode: 'ask', expected_revision: 2 }]);

    state.rebase([{ ...first, mode: 'ask', revision: 2 }]);
    expect(state.changes).toEqual([]);
    expect(state.policy('second')).toBeUndefined();
  });

  it('does not turn another administrator’s change to an untouched tool into a draft', (): void => {
    const state = new InvocationPolicyDraftState([first, second]);
    state.setMode('first', 'ask');
    state.rebase([{ ...first, revision: 3 }, { ...second, mode: 'ask', revision: 4 }]);

    expect(state.mode('second')).toBe('ask');
    expect(state.changes).toEqual([{ tool_id: 'first', mode: 'ask', expected_revision: 3 }]);
  });

  it('clears conflict warnings only for changes that no longer need a save', (): void => {
    const state = new InvocationPolicyDraftState([first, second]);
    state.setMode('first', 'ask');
    state.setMode('second', 'ask');
    state.recordConflicts([
      { tool_id: 'first', expected_revision: 1, current_mode: 'direct', current_revision: 2 },
      { tool_id: 'second', expected_revision: 2, current_mode: 'direct', current_revision: 3 }
    ]);
    state.accept([{ ...first, mode: 'ask', revision: 3 }]);
    expect(state.hasConflict('first')).toBe(false);
    expect(state.hasConflict('second')).toBe(true);
    state.rebase([{ ...first, mode: 'ask', revision: 3 }, { ...second, mode: 'ask', revision: 4 }]);
    expect(state.hasConflict('second')).toBe(false);
    expect(state.changes).toEqual([]);
  });

  it('ignores edits when a save is pending or the tool has no policy', (): void => {
    let saving = true;
    const state = new InvocationPolicyDraftState([first], () => !saving);
    state.setMode('first', 'ask');
    expect(state.mode('first')).toBe('direct');
    saving = false;
    state.setMode('constructor', 'ask');
    expect(state.policy('constructor')).toBeUndefined();
    expect(state.changes).toEqual([]);
  });
});
