import type { ResolvedPathname } from '$app/types';
import { accessPaths, permissionGroupHref, type GroupPermissionsTab } from '#lib/workspace/access-navigation.js';
import { matchedPathname, resolveWorkspaceHref } from '#lib/workspace/navigation.js';
import { eligibleTab, type PermissionPickers, type TargetPicker } from './target-pickers.js';

type Selection = { picker: TargetPicker | null; id: string | null; valid: boolean };

function selection(query: URLSearchParams, { available, unavailable }: PermissionPickers): Selection {
  if (!query.size && available.length) return { picker: available[0], id: null, valid: true };
  const invalid = { picker: null, id: null, valid: false };
  if (unavailable.some((key) => query.has(key))) return invalid;
  const matches = available.flatMap((picker) => [
    ...query.getAll(picker.kind).map((id) => ({ picker, id, valid: picker.valid(id) })),
    ...('directory' in picker ? query.getAll(picker.emptyKey).map((value) => ({ picker, id: null, valid: value === '' })) : [])
  ]);
  return matches.length === 1 ? matches[0] : invalid;
}

export class GroupPermissionsRouteState {
  constructor(private readonly location: () => URL, readonly pickers: () => PermissionPickers) {}

  readonly selection = $derived.by(() => selection(this.location().searchParams, this.pickers()));

  get requestedTab(): GroupPermissionsTab {
    switch (matchedPathname(this.location().pathname)) {
      case accessPaths.filesystem: return 'filesystem';
      case accessPaths['tool-exposure']: return 'tool-exposure';
      case accessPaths.skills: return 'skills';
      default: return 'connectors';
    }
  }

  get activeTab(): GroupPermissionsTab {
    const { picker } = this.selection;
    return picker ? eligibleTab(picker, this.requestedTab) : this.requestedTab;
  }

  get description(): string {
    const { picker } = this.selection;
    if (picker && 'directory' in picker && picker.scopeLabel) return picker.scopeLabel;
    const label = picker?.label.toLowerCase() ?? 'target';
    return `Choose ${/^[aeiou]/.test(label) ? 'an' : 'a'} ${label} to review permissions.`;
  }

  navigationDecision(editor: { saving: boolean; dirty: boolean }, routeId: string | null | undefined, willUnload: boolean, destination?: URL): 'allow' | 'block' | 'confirm' {
    if (editor.saving) return 'block';
    if (!editor.dirty) return 'allow';
    if (!willUnload && destination && routeId?.startsWith(accessPaths.permissions + '/')) {
      const next = new GroupPermissionsRouteState(() => destination, this.pickers);
      const current = this.selection;
      const selection = next.selection;
      if (selection.valid && current.picker === selection.picker && current.id === selection.id && this.activeTab === next.activeTab) return 'allow';
    }
    return 'confirm';
  }

  selectionHref(id: string): ResolvedPathname {
    const { picker, valid } = this.selection;
    if (!picker) throw new Error('Unavailable permission target');
    return !('directory' in picker) && valid
      ? permissionGroupHref(this.activeTab, this.location(), id)
      : resolveWorkspaceHref(picker.href(this.activeTab, id));
  }
}
