import type { GroupPermissionsInitialTarget } from '#lib/admin/group-permissions.js';

const access = '/admin/access';
const permissions = `${access}/permissions`;

export const accessPaths = {
  groups: access,
  namespaces: `${access}/namespaces`,
  permissions,
  connectors: `${permissions}/connectors`,
  filesystem: `${permissions}/filesystem`,
  agentTokens: `${access}/agent-tokens`
} as const;

export const accessSections = [
  { id: 'groups', label: 'Groups', href: accessPaths.groups },
  { id: 'namespaces', label: 'Shared namespaces', href: accessPaths.namespaces },
  { id: 'agentTokens', label: 'Agent tokens', href: accessPaths.agentTokens },
  { id: 'permissions', label: 'Permissions', href: accessPaths.connectors }
] as const;

export type AccessSection = (typeof accessSections)[number];

/** Shared namespaces belong to the filesystem, so the section is absent when the deployment has none. */
export function availableAccessSections(filesystemEnabled: boolean): readonly AccessSection[] {
  return filesystemEnabled ? accessSections : accessSections.filter((section): boolean => section.id !== 'namespaces');
}

export type GroupPermissionsTab = 'connectors' | 'filesystem';

export function accessSection(pathname: string): AccessSection['id'] {
  if (pathname === accessPaths.permissions || pathname.startsWith(`${accessPaths.permissions}/`)) return 'permissions';
  return accessSections.find((link) => link.href === pathname)?.id ?? 'groups';
}

export function permissionEditorHref(tab: GroupPermissionsTab, groupId: string | null = null, target: GroupPermissionsInitialTarget | null = null): string {
  const parameters: string[] = [];
  if (groupId !== null) parameters.push(`group=${encodeURIComponent(groupId)}`);
  if (tab === 'connectors' && target !== null) {
    parameters.push(`connector=${encodeURIComponent(target.connectorId)}`, `operation=${encodeURIComponent(target.operationId)}`);
  }
  return parameters.length ? `${accessPaths[tab]}?${parameters.join('&')}` : accessPaths[tab];
}
