import { getContext, setContext, type Snippet } from 'svelte';
import { configuredWorkspaceSession, type WorkspaceSessionPresentation } from './session-presentation.js';

interface WorkspaceSessionContext {
  readonly presentation: () => WorkspaceSessionPresentation;
  readonly accountContent: () => Snippet<[compact: boolean]> | undefined;
}

export const workspaceSessionKey = Symbol('workspace-session');

const configuredContext: WorkspaceSessionContext = {
  presentation: () => configuredWorkspaceSession,
  accountContent: () => undefined
};

export function provideWorkspaceSession(session: WorkspaceSessionContext): void {
  setContext(workspaceSessionKey, session);
}

export function useWorkspaceSession(): WorkspaceSessionContext {
  return getContext<WorkspaceSessionContext | undefined>(workspaceSessionKey) ?? configuredContext;
}
