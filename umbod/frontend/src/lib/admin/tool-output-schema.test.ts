import { describe, expect, test } from 'vitest';
import { normalizeNullableToolOutputSchema } from './tool-output-schema';

describe('tool output schema normalization', () => {
  test('preserves an empty declared schema as available', () => {
    expect(normalizeNullableToolOutputSchema({})).toEqual({ status: 'available', schema: {} });
  });

  test('normalizes null as not declared', () => {
    expect(normalizeNullableToolOutputSchema(null)).toEqual({ status: 'not-declared' });
  });
});
