import { render } from 'svelte/server';
import { createRawSnippet } from 'svelte';
import { describe, expect, it } from 'vitest';
import { groupPicker } from './permission-catalogue.test-support.js';
import GroupPermissionsPage from './GroupPermissionsPage.svelte';
import GroupPermissionsGroupHeader from './GroupPermissionsGroupHeader.svelte';

describe('shared group permissions presentation', () => {
  it.each(['connectors', 'filesystem'] as const)('renders the %s page with the shared heading and navigation', (activeTab): void => {
    const children = createRawSnippet(() => ({ render: (): string => '<p>Permission editor content</p>' }));
    const body = render(GroupPermissionsPage, { props: { activeTab, picker: groupPicker, description: 'Assign group access.', children } }).body;
    expect(body).toContain('aria-labelledby="group-permissions-title"');
    expect(body).toContain('Assign group access.');
    expect(body).not.toContain('Manage groups');
    expect(body).not.toContain('href="/admin/access"');
    expect(body).toContain('Permission editor content');
    expect(body).toMatch(new RegExp('href="/admin/access/permissions/' + activeTab + '"[^>]*aria-current="page"'));
  });

  it('renders group metadata with an optional scope badge', (): void => {
    const badge = createRawSnippet(() => ({ render: (): string => '<span>Root only</span>' }));
    const body = render(GroupPermissionsGroupHeader, { props: { groupId: 'provider-team', label: 'Support Team', description: 'Shared group description', badge } }).body;
    expect(body).toContain('Support Team');
    expect(body).toContain('Shared group description');
    expect(body).toContain('>Group ID: <code>provider-team</code></p>');
    expect(body).toContain('Root only');
    expect(body).toMatch(/aria-hidden="true"[^>]*>ST/);
  });

  it('omits missing group descriptions and scope badges', (): void => {
    const body = render(GroupPermissionsGroupHeader, { props: { groupId: 'team', label: 'Team', description: '' } }).body;
    expect(body.match(/<p[ >]/g)).toHaveLength(1);
    expect(body).not.toContain('Root only');
  });
});
