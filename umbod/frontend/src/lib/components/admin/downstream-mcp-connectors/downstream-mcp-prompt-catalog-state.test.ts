import { describe, expect, test } from 'vitest';
import { DownstreamMcpPromptCatalogState } from './downstream-mcp-prompt-catalog-state.svelte';

describe('DownstreamMcpPromptCatalogState', () => {
  test('toggle creates dirty payload and finishSave clears dirty', () => {
    const state = new DownstreamMcpPromptCatalogState({
      prompts: [
        {
          name: 'summarize',
          description: 'Summarize',
          arguments: [],
          activation_status: 'disabled'
        }
      ]
    });

    state.setPromptActivation('summarize', true);
    expect(state.dirty).toBe(true);
    expect(JSON.parse(state.activationRequestJson())).toEqual([
      { promptId: 'summarize', activationStatus: 'enabled' }
    ]);

    state.finishSave({ summarize: 'enabled' });
    expect(state.dirty).toBe(false);
  });
});
