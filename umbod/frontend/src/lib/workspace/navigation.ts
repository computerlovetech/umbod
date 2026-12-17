import { resolve } from '$app/paths';
import type { PathnameWithSearchOrHash, ResolvedPathname } from '$app/types';
import { accessPaths } from './access-navigation.js';

export type WorkspaceHref = `/${PathnameWithSearchOrHash}`;

type KitPathnameArgs = Parameters<typeof resolve<PathnameWithSearchOrHash>>;

export function resolveWorkspaceHref(href: WorkspaceHref): ResolvedPathname {
  return resolve<PathnameWithSearchOrHash>(...([href.slice(1)] as KitPathnameArgs));
}

export type WorkspaceNavigationIcon =
  | 'dashboard'
  | 'files'
  | 'gettingStarted'
  | 'settings'
  | 'key'
  | 'administration'
  | 'connectors'
  | 'groups'
  | 'permissions'
  | 'analytics';

export interface WorkspaceNavigationItem {
  id: string;
  label: string;
  href: WorkspaceHref;
  icon?: WorkspaceNavigationIcon;
  startsSection?: boolean;
}

export interface WorkspaceAccountLink {
  label: string;
  href: WorkspaceHref;
  icon: WorkspaceNavigationIcon;
}

export const workspacePresentation = {
  workspaceLabel: 'Workspace',
  homeHref: '/dashboard' as const,
  accountFallback: 'Your account',
  sidebarLabel: 'Workspace sidebar',
  navigationLabel: 'Workspace navigation'
};

export const personalInsightsHref = '/insights/agent-behaviour';
export const personalInsightsLogsHref = '/insights/logs';
export const workspaceSettingsHref = '/settings';
export const workspaceTokensHref = `${workspaceSettingsHref}/tokens`;

export const workspaceAccountLinks: readonly WorkspaceAccountLink[] = [
  { label: 'Account settings', href: workspaceSettingsHref, icon: 'settings' },
  { label: 'Access tokens', href: workspaceTokensHref, icon: 'key' }
];

const dashboardNavigation = [
  { id: 'dashboard', label: 'Dashboard', href: '/dashboard', icon: 'dashboard' },
  { id: 'connectors', label: 'Connectors', href: '/connectors', icon: 'connectors' },
  { id: 'files', label: 'Files', href: '/files', icon: 'files' },
  { id: 'insights', label: 'Insights', href: personalInsightsHref, icon: 'analytics' },
  { id: 'gettingStarted', label: 'Getting started', href: '/getting-started', icon: 'gettingStarted' }
] as const satisfies readonly WorkspaceNavigationItem[];

const administratorWorkspaceNavigation: readonly WorkspaceNavigationItem[] = [
  ...dashboardNavigation,
  { id: 'administration', label: 'Administration', href: '/admin/connectors', icon: 'administration', startsSection: true }
];

export const agentBehaviourFindingsHref = '/admin/insights/agent-behaviour';
export const skillSourcesHref = '/admin/skill-sources';
export const systemSettingsHref = '/admin/system-settings';
export const agentDiagnosticsHref = '/admin/agent-diagnostics';
export const agentDiagnosticsReportingHref = `${systemSettingsHref}?section=agent-diagnostics`;
export const providerGroupMappingsHref = `${systemSettingsHref}?section=provider-group-mappings`;
export const toolExposureHref = `${systemSettingsHref}?section=tool-exposure`;
export const portableConnectorSettingsHref = `${systemSettingsHref}?section=portable-connectors`;

export function legacyAgentDiagnosticsTarget(url: URL): string {
  const params = new URLSearchParams(url.search);
  const reporting = params.get('tab') === 'reporting';
  const target = new URL(reporting ? agentDiagnosticsReportingHref : agentDiagnosticsHref, url.origin);
  for (const [name, value] of params) {
    if (name !== 'tab' && (!reporting || name !== 'section')) target.searchParams.append(name, value);
  }
  return `${target.pathname}${target.search}${new URL(url.href).hash}`;
}

export const administrationNavigation: readonly WorkspaceNavigationItem[] = [
  { id: 'connectors', label: 'Connectors', href: '/admin/connectors', icon: 'connectors' },
  { id: 'skillSources', label: 'Skill Sources', href: skillSourcesHref, icon: 'files' },
  { id: 'access', label: 'Access', href: accessPaths.groups, icon: 'permissions' },
  { id: 'insights', label: 'Insights', href: agentBehaviourFindingsHref, icon: 'analytics' },
  { id: 'agentDiagnostics', label: 'Agent diagnostics', href: agentDiagnosticsHref, icon: 'administration' },
  { id: 'systemSettings', label: 'System settings', href: systemSettingsHref, icon: 'settings' }
];

export const administrationPresentation = {
  ...workspacePresentation,
  workspaceLabel: 'Administration',
  navigationDescription: 'Manage this Umbod instance',
  sidebarLabel: 'Administration sidebar',
  navigationLabel: 'Administration navigation'
};

function isWithin(pathname: string, root: string): boolean {
  return pathname === root || pathname.startsWith(`${root}/`);
}

const workspaceRoots = ['/admin', '/dashboard', '/connectors', '/files', '/insights', '/getting-started', workspaceSettingsHref];

const workspaceReturnPaths = [
  ...dashboardNavigation.map((item) => item.href),
  '/getting-started/telemetry', '/insights', '/insights/activity', personalInsightsLogsHref,
  workspaceSettingsHref, workspaceTokensHref
] as const satisfies readonly WorkspaceHref[];

type WorkspaceReturnPath = (typeof workspaceReturnPaths)[number];

export function workspaceReturnHref(href: string): WorkspaceReturnPath | `${WorkspaceReturnPath}?${string}` | `${WorkspaceReturnPath}#${string}` {
  if (!href.startsWith('/') || href.startsWith('//')) return workspacePresentation.homeHref;
  const end = href.search(/[?#]/);
  const pathname = matchedPathname(end === -1 ? href : href.slice(0, end));
  const path = workspaceReturnPaths.find((candidate) => candidate === pathname);
  if (path === undefined) return workspacePresentation.homeHref;
  if (href[end] === '?') return `${path}?${href.slice(end + 1)}`;
  if (href[end] === '#') return `${path}#${href.slice(end + 1)}`;
  return path;
}

export function matchedPathname(urlPathname: string): string {
  const resolvedRoot = resolve('/');
  const root = resolvedRoot.startsWith('/') ? resolvedRoot : resolveRelativeRoot(resolvedRoot, urlPathname);
  const pathname = urlPathname.startsWith(root) ? urlPathname.slice(root.length - 1) : urlPathname;
  try {
    return pathname.split('%25').map((part): string => decodeURI(part)).join('%25');
  } catch {
    return pathname;
  }
}

function resolveRelativeRoot(root: string, pathname: string): string {
  const current = new URL('https://umbod.invalid');
  current.pathname = pathname;
  return new URL(root, current).pathname;
}

export function suppressesApplicationHeader(routeId: string | null, pathname: string): boolean {
  if (routeId === null) return workspaceRoots.some((root): boolean => isWithin(pathname, root));
  return routeId === '/dashboard/preview' || isWithin(routeId, '/(workspace)') || isWithin(routeId, '/admin') || isWithin(routeId, '/setup');
}

export function participatesInWorkspaceNavigation(pathname: string): boolean {
  if (isWithin(pathname, '/dashboard/preview')) return false;
  return workspaceRoots.some((root): boolean => isWithin(pathname, root));
}

export function workspaceNavigation(adminAllowed: boolean): readonly WorkspaceNavigationItem[] {
  return adminAllowed ? administratorWorkspaceNavigation : dashboardNavigation;
}
