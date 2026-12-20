import { resolve } from '$app/paths';
import type { ResolvedPathname } from '$app/types';

const access = '/admin/access';
const permissions = `${access}/permissions`;

export const accessPaths = {
  groups: access,
  namespaces: `${access}/namespaces`,
  permissions,
  connectors: `${permissions}/connectors`,
  skills: `${permissions}/skills`,
  filesystem: `${permissions}/filesystem`,
  'tool-exposure': `${permissions}/tool-exposure`,
  agentTokens: `${access}/agent-tokens`
} as const;

export const accessSections = [
  { id: 'groups', label: 'Groups', href: accessPaths.groups },
  { id: 'namespaces', label: 'Shared namespaces', href: accessPaths.namespaces },
  { id: 'agentTokens', label: 'Agent tokens', href: accessPaths.agentTokens },
  { id: 'permissions', label: 'Permissions', href: accessPaths.connectors }
] as const;

export type GroupPermissionsTab = 'connectors' | 'skills' | 'filesystem' | 'tool-exposure';

export function accessSection(pathname: string): (typeof accessSections)[number]['id'] {
  if (pathname === accessPaths.permissions || pathname.startsWith(`${accessPaths.permissions}/`)) return 'permissions';
  return accessSections.find((link) => link.href === pathname)?.id ?? 'groups';
}

type PermissionEditorPath = typeof accessPaths[GroupPermissionsTab];

export function permissionGroupHref(tab: GroupPermissionsTab, location: URL, groupId: string): ResolvedPathname {
  const query = new URLSearchParams(location.search);
  query.set('group', groupId);
  return resolve(`admin/access/permissions/${tab}?${query}${location.hash}`);
}

export function permissionEditorHref(tab: GroupPermissionsTab, groupId: string | null = null): PermissionEditorPath | `${PermissionEditorPath}?${string}` {
  return groupId === null ? accessPaths[tab] : `${accessPaths[tab]}?group=${encodeURIComponent(groupId)}`;
}
