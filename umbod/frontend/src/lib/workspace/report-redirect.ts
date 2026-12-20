import { redirect } from '@sveltejs/kit';
import { agentBehaviourFindingsHref, resolveWorkspaceHref } from './navigation';

export function redirectToReports({ url }: { url: URL }): never {
  redirect(307, `${resolveWorkspaceHref(agentBehaviourFindingsHref)}${url.search}${new URL(url.href).hash}`);
}
