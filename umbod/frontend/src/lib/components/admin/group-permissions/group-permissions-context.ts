import { createContext } from 'svelte';
import type { PermissionWorkspace } from './permission-workspace.svelte';

export const [getGroupPermissionsWorkspace, setGroupPermissionsWorkspace] = createContext<PermissionWorkspace>();
