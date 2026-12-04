import { describe, expect, test } from 'vitest';
import { WorkspaceNavigationHistory } from './navigation-history.svelte';

function location(path: string): URL {
  return new URL(path, 'https://umbod.test');
}

describe('workspace navigation history', (): void => {
  test('direct administration entry returns to Dashboard without an entrance animation', (): void => {
    const history = new WorkspaceNavigationHistory(location('/admin/access'), true);
    expect(history.returnHref).toBe('/dashboard');
    expect(history.transition).toBeNull();
  });

  test.each(['/files', '/connectors'])('remembers successful personal location %s including query and fragment', (destination: string): void => {
    const history = new WorkspaceNavigationHistory(location('/dashboard'), true);
    history.completeNavigation(location(`${destination}?sort=name#selected`), true);
    history.startNavigation(location(`${destination}?sort=name#selected`), location('/admin/connectors'), true);
    history.completeNavigation(location('/admin/connectors'), true);
    history.completeNavigation(location('/admin/access'), true);
    expect(history.returnHref).toBe(`${destination}?sort=name#selected`);
  });

  test.each(['/dashboard/preview', '/dashboard/%70review', '/login', '/admin', '/admin/access', '/administrator', '/files-other', 'https://other.test/files'])('ignores non-workspace or administrative return destination %s', (path: string): void => {
    const history = new WorkspaceNavigationHistory(location('/getting-started/telemetry'), true);
    history.completeNavigation(location(path), true);
    expect(history.returnHref).toBe('/getting-started/telemetry');
  });

  test.each([
    ['/dashboard', '/admin/connectors', 'forward'],
    ['/admin/access', '/getting-started/telemetry', 'backward'],
    ['/admin/connectors', '/admin/access', null],
    ['/dashboard', '/files', null],
    ['/login', '/admin/access', null],
    ['/dashboard/preview', '/admin/access', null],
    ['/admin/access', '/dashboard/preview', null],
    ['/dashboard/%70review', '/admin/access', null],
    ['/files-other', '/admin/access', null],
    ['/dashboard', 'https://other.test/admin/access', null]
  ] as const)('navigation from %s to %s selects %s sidebar motion', (from: string, to: string, transition): void => {
    const history = new WorkspaceNavigationHistory(location(from), true);
    history.startNavigation(location(from), location(to), true);
    expect(history.transition).toBe(transition);
  });

  test('same-context and external navigation clear previous transition without changing the remembered page', (): void => {
    const history = new WorkspaceNavigationHistory(location('/files'), true);
    history.startNavigation(location('/files'), location('/admin/connectors'), true);
    expect(history.transition).toBe('forward');
    history.startNavigation(location('/admin/connectors'), location('/admin/access'), true);
    expect(history.transition).toBeNull();
    history.startNavigation(location('/admin/access'), null, true);
    expect(history.transition).toBeNull();
    expect(history.returnHref).toBe('/files');
  });

  test('navigation attempts do not replace the last successfully visited workspace page', (): void => {
    const history = new WorkspaceNavigationHistory(location('/files'), true);
    history.startNavigation(location('/files'), location('/getting-started'), true);
    expect(history.returnHref).toBe('/files');
    history.completeNavigation(location('/getting-started'), true);
    expect(history.returnHref).toBe('/getting-started');
  });

  test('captures fragment and shallow-history changes from the current successful source', (): void => {
    const history = new WorkspaceNavigationHistory(location('/files?sort=name'), true);
    history.startNavigation(location('/files?sort=date#document'), location('/admin/access'), true);
    expect(history.returnHref).toBe('/files?sort=date#document');
    history.startNavigation(location('/admin/access'), location('/files?sort=name#earlier'), true);
    history.completeNavigation(location('/files?sort=name#earlier'), true);
    history.startNavigation(location('/files?sort=name#back'), location('/admin/access'), true);
    expect(history.returnHref).toBe('/files?sort=name#back');
  });

  test('error locations never replace a successful return destination and clear pending entrance motion', (): void => {
    const history = new WorkspaceNavigationHistory(location('/files'), true);
    history.completeNavigation(location('/files/missing'), false);
    history.startNavigation(location('/files/missing'), location('/admin/access'), false);
    expect(history.transition).toBeNull();
    history.completeNavigation(location('/admin/access'), false);
    expect(history.returnHref).toBe('/files');
    expect(history.transition).toBeNull();
  });

  test('an unsuccessful initial workspace URL retains the Dashboard fallback', (): void => {
    const history = new WorkspaceNavigationHistory(location('/files/missing'), false);
    expect(history.returnHref).toBe('/dashboard');
  });

  test('direct preview entry retains the Dashboard fallback when entering Administration', (): void => {
    const preview = location('/dashboard/preview?mode=demo#summary');
    const admin = location('/admin/connectors');
    const history = new WorkspaceNavigationHistory(preview, true);
    history.startNavigation(preview, admin, true);
    history.completeNavigation(admin, true);
    expect(history.returnHref).toBe('/dashboard');
    expect(history.transition).toBeNull();
  });

  test('histories remain isolated between application instances', (): void => {
    const first = new WorkspaceNavigationHistory(location('/files'), true);
    const second = new WorkspaceNavigationHistory(location('/admin/connectors'), true);
    first.completeNavigation(location('/getting-started/telemetry'), true);
    expect(first.returnHref).toBe('/getting-started/telemetry');
    expect(second.returnHref).toBe('/dashboard');
  });
});
