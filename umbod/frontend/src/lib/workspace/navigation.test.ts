import { describe, expect, test } from 'vitest';
import { availableAccessSections } from './access-navigation';
import { administrationNavigation, workspaceAccountLinks, workspaceNavigation } from './navigation';

describe('contextual workspace navigation', (): void => {
  test('ordinary workspace links carry the preview icons without exposing administration', (): void => {
    const links = workspaceNavigation(false);
    expect(links.map((link): string => link.id)).toEqual(['dashboard', 'connectors', 'files', 'insights', 'gettingStarted']);
    expect(links.map((link): string | undefined => link.icon)).toEqual(['dashboard', 'connectors', 'files', 'analytics', 'gettingStarted']);
    expect(links.map((link): string => link.href)).toEqual(['/dashboard', '/connectors', '/files', '/insights/agent-behaviour', '/getting-started']);
    expect(links.some((link): boolean => link.href.startsWith('/admin'))).toBe(false);
  });

  test('authorized workspace adds one divided Administration entry', (): void => {
    const links = workspaceNavigation(true);
    expect(links).toHaveLength(6);
    expect(links[5]).toEqual({
      id: 'administration', label: 'Administration', href: '/admin/connectors',
      icon: 'administration', startsSection: true
    });
  });

  test('account destinations are separate from both workspace and administration navigation', (): void => {
    expect(workspaceAccountLinks.map((link): readonly [string, string] => [link.label, link.href])).toEqual([
      ['Account settings', '/settings'],
      ['Access tokens', '/settings/tokens']
    ]);
  });

  test('administration sidebar shows only administration destinations', (): void => {
    expect(administrationNavigation.map((link): string => link.href)).toEqual([
      '/admin/connectors', '/admin/access', '/admin/insights/agent-behaviour', '/admin/agent-diagnostics', '/admin/system-settings'
    ]);
    expect(administrationNavigation.map((link): string | undefined => link.icon)).toEqual([
      'connectors', 'permissions', 'analytics', 'administration', 'settings'
    ]);
    expect(administrationNavigation.map((link): string => link.id)).toEqual([
      'connectors', 'access', 'insights', 'agentDiagnostics', 'systemSettings'
    ]);
    expect(new Set(administrationNavigation.map((link): string => link.id)).size).toBe(5);
    expect(administrationNavigation.filter((link): boolean => link.startsSection === true).map((link): string => link.href)).toEqual([]);
  });
});

describe('navigation without the filesystem', (): void => {
  test.each([false, true])('leaves Files out of the workspace links (administrator: %s)', (adminAllowed): void => {
    const links = workspaceNavigation(adminAllowed, false);
    expect(links.map((link): string => link.id)).toEqual(['dashboard', 'connectors', 'insights', 'gettingStarted', ...(adminAllowed ? ['administration'] : [])]);
    expect(links.some((link): boolean => link.href === '/files')).toBe(false);
  });

  test('keeps Files when the filesystem is enabled', (): void => {
    expect(workspaceNavigation(false, true)).toEqual(workspaceNavigation(false));
    expect(workspaceNavigation(false, true).some((link): boolean => link.href === '/files')).toBe(true);
  });

  test('leaves Shared namespaces out of the Access sections only when the filesystem is off', (): void => {
    expect(availableAccessSections(false).map((section): string => section.id)).toEqual(['groups', 'agentTokens', 'permissions']);
    expect(availableAccessSections(true).map((section): string => section.id)).toEqual(['groups', 'namespaces', 'agentTokens', 'permissions']);
  });
});
