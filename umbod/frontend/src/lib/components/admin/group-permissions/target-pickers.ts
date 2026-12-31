import type { PermissionTargetCatalogue } from '#lib/admin/permission-targets.js';
import { permissionUserIdSchema, type PermissionUser, type PermissionUserDirectory } from '#lib/admin/permission-users.js';
import type { AdminApi } from '#lib/admin/infrastructure/admin-api.js';
import type { AgentTokens } from '#lib/admin/agent-tokens/port.js';
import { agentIdSchema } from '#lib/admin/agent-tokens/domain/schemas.js';
import { accessPaths, permissionEditorHref, type GroupPermissionsTab } from '#lib/workspace/access-navigation.js';
import type { WorkspaceHref } from '#lib/workspace/navigation.js';

export type TargetEntry = Readonly<{ id: string; label: string; description: string }>;
export type ManagedEntry = TargetEntry & { issue: string | null };
export type GroupSource = Readonly<{ group_id: string; instance_id: string }>;
export type SourceLabel = (source: GroupSource) => string;

type Presentation = {
  kind: string;
  label: string;
  heading: string;
  href(tab: GroupPermissionsTab, id: string | null): WorkspaceHref;
  valid(id: string): boolean;
};

export type ManagedPresentation = Presentation & {
  emptyKey: string;
  management?: WorkspaceHref;
  scopeLabel?: string;
  directory(api: AdminApi): ManagedDirectory;
};

export type DirectoryPage = { entries: readonly ManagedEntry[]; hasMore: boolean };

export interface SearchDirectory {
  search(query: string, signal: AbortSignal): Promise<DirectoryPage>;
  exact(id: string, signal: AbortSignal): Promise<ManagedEntry>;
}

export interface ListedDirectory {
  list(): Promise<readonly ManagedEntry[]>;
  labels(): Promise<SourceLabel>;
}

export type ManagedDirectory = ListedDirectory | SearchDirectory;

type Policy = {
  tabs: readonly GroupPermissionsTab[];
  optIn: readonly GroupPermissionsTab[];
};

export type ManagedPicker = ManagedPresentation & Policy;
export type TargetPicker = ManagedPicker | (Presentation & Policy);
export type PermissionPickers = {
  available: readonly TargetPicker[];
  unavailable: readonly string[];
};

const groups: Presentation = {
  kind: 'group', heading: 'Groups', label: 'Group',
  valid: (id) => id.trim().length > 0 && !id.includes('\uFFFD'),
  href: permissionEditorHref
};

export const agents = {
  kind: 'agent', heading: 'Agents', label: 'Agent',
  emptyKey: 'agents', management: accessPaths.agentTokens,
  valid: (id) => agentIdSchema.safeParse(id).success,
  href: (tab, id) => id === null ? `${accessPaths[tab]}?agents` : `${accessPaths[tab]}?agent=${encodeURIComponent(id)}`,
  directory: ({ agentTokens, groups }: { agentTokens: Pick<AgentTokens, 'list'>; groups: Pick<AdminApi['groups'], 'list'> }): ManagedDirectory => ({
    async list(): Promise<ManagedEntry[]> {
      const list = await agentTokens.list();
      return list.map((item) => ({
        id: item.agent_id, label: item.display_name,
        issue: item.stale_memberships.length ? 'Repair stale memberships in Agents before editing permissions.' : null,
        description: list.some((other) => other !== item && other.display_name === item.display_name) ? item.agent_id : ''
      }));
    },
    async labels(): Promise<SourceLabel> {
      return sourceLabels(await groups.list());
    }
  })
} satisfies ManagedPresentation;

function userEntry({ user_id, name }: PermissionUser): ManagedEntry {
  const label = name.trim();
  return { id: user_id, label: label || user_id, description: label ? user_id : '', issue: null };
}

const users = {
  kind: 'user', heading: 'Users', label: 'User', emptyKey: 'users',
  scopeLabel: 'Direct permissions only',
  valid: (id) => permissionUserIdSchema.safeParse(id).success,
  href: (tab, id) => id === null ? `${accessPaths[tab]}?users` : `${accessPaths[tab]}?user=${encodeURIComponent(id)}`,
  directory: ({ permissionUsers }: { permissionUsers: PermissionUserDirectory }): SearchDirectory => ({
    async search(query, signal): Promise<DirectoryPage> {
      const page = await permissionUsers.searchUsers(query, signal);
      return { entries: page.users.map(userEntry), hasMore: page.has_more };
    },
    async exact(id, signal): Promise<ManagedEntry> {
      return userEntry(await permissionUsers.getUser(id, signal));
    }
  })
} satisfies ManagedPresentation;

export const presentations = [groups, agents, users] as const;

const categories = [
  ['connectors', 'connectors'], ['skills', 'skills'], ['filesystem', 'filesystem'], ['tool-exposure', 'tool_exposure']
] as const;

export function composePickers(
  catalogue: PermissionTargetCatalogue,
  adapters: readonly (Presentation | ManagedPresentation)[]
): PermissionPickers {
  const keys = adapters.flatMap((adapter) => 'directory' in adapter ? [adapter.kind, adapter.emptyKey] : [adapter.kind]);
  if (new Set(keys).size !== keys.length) throw new Error('Ambiguous permission picker keys');
  const available: TargetPicker[] = [];
  const unavailable = catalogue.targets.filter(({ kind }) => !adapters.some((adapter) => adapter.kind === kind)).map(({ kind }) => kind);
  for (const adapter of adapters) {
    const policy = catalogue.targets.find(({ kind }) => kind === adapter.kind);
    const managed = 'directory' in adapter;
    if (!policy) {
      unavailable.push(adapter.kind);
      if (managed) unavailable.push(adapter.emptyKey);
      continue;
    }
    if (managed !== (policy.administration === 'replacement')) throw new Error('Unsupported permission administration');
    const tabs: GroupPermissionsTab[] = [];
    const optIn: GroupPermissionsTab[] = [];
    for (const [tab, domain] of categories) {
      const match = policy.domains.find((entry) => entry.domain === domain);
      if (!match) continue;
      tabs.push(tab);
      if (match.requires_opt_in) optIn.push(tab);
    }
    if (!tabs.length) throw new Error('Missing permission categories');
    available.push({ ...adapter, tabs, optIn });
  }
  return { available, unavailable };
}

export function eligibleTab(picker: TargetPicker, tab: GroupPermissionsTab): GroupPermissionsTab {
  return picker.tabs.includes(tab) ? tab : picker.tabs[0];
}

export function sourceLabels(options: readonly (GroupSource & { label: string })[]): SourceLabel {
  return ({ group_id, instance_id }) => {
    const match = options.find((option) => option.group_id === group_id && option.instance_id === instance_id);
    if (!match) return group_id;
    return options.some((other) => other !== match && other.label === match.label) ? `${match.label} (${group_id})` : match.label;
  };
}

const labels = { connectors: 'Connectors', skills: 'Skills', filesystem: 'Filesystem', 'tool-exposure': 'Tool exposure' };

export function categoryLinks(picker: TargetPicker, targetId: string | null): { id: string; label: string; href: WorkspaceHref }[] {
  return picker.tabs.map((id) => ({ id, label: labels[id], href: picker.href(id, targetId) }));
}
