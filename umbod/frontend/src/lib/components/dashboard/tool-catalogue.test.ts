import { render } from 'svelte/server';
import { describe, expect, test } from 'vitest';
import type { CatalogueCapability } from '#lib/dashboard/domain/schemas.js';
import CatalogueCapabilities from './CatalogueCapabilities.svelte';
import ToolDescription from '#lib/components/domains/tools/ToolDescription.svelte';

const tool: CatalogueCapability = {
  kind: 'tool', key: 'search_meetings', name: 'Search meetings',
  description: 'Find meetings by attendee.',
  input_schema: {
    type: 'object',
    properties: {
      attendee_email: { type: 'string', title: 'Attendee email', description: 'Email address to match' },
      limit: { type: 'integer', description: 'Maximum number of meetings' }
    },
    required: ['attendee_email']
  },
  output_schema: { status: 'present', schema: { type: 'object', properties: { meetings: { type: 'array', items: { type: 'object' } } } } }
};

describe('user actions', () => {
  test('keeps technical details collapsed and permission controls absent', (): void => {
    const body = render(CatalogueCapabilities, { props: { capabilities: [tool] } }).body;
    expect(body).toContain('Find meetings by attendee.');
    expect(body).toContain('Technical details');
    expect(body).toContain('aria-expanded="false"');
    expect(body).not.toMatch(/search_meetings|attendee_email|schema|parameters|checkbox|switch|Invocation|Not declared/);
  });

  test('formats the name when a description is missing', (): void => {
    const body = render(CatalogueCapabilities, { props: { capabilities: [{ ...tool, description: '', name: 'search_meetings' }] } }).body;
    expect(body).toContain('Search meetings');
  });
});

describe('shared compact tool descriptions', () => {
  test('long descriptions are collapsed and remain available through an explicit disclosure', (): void => {
    const description = 'Lengthy tool instructions. '.repeat(100);
    const body = render(ToolDescription, { props: { description } }).body;
    expect(body).toContain('aria-hidden="true"');
    expect(body).toContain('class="preview');
    expect(body).toContain('Show full description');
    expect(body).not.toContain('Hide full description');
    expect(body).toContain(description);
    expect(body).toContain('aria-expanded="false"');
  });

  test('short descriptions do not add unnecessary disclosure controls', (): void => {
    const body = render(ToolDescription, { props: { description: 'List all meetings.' } }).body;
    expect(body).toContain('List all meetings.');
    expect(body).not.toContain('<button');
  });

  test('empty descriptions do not render placeholders', (): void => {
    const body = render(ToolDescription, { props: { description: '' } }).body;
    expect(body).not.toContain('<p');
    expect(body).not.toContain('<button');
  });
});
