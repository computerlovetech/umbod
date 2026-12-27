import { accessPaths } from '#lib/workspace/access-navigation.js';
import { agentDiagnosticsHref, matchedPathname, skillSourcesHref, systemSettingsHref } from '#lib/workspace/navigation.js';

type AdminShellPresentation = {
  activeItem: 'connectors' | 'skillSources' | 'access' | 'agentDiagnostics' | 'systemSettings';
  navigationScope?: string;
  contentScrollScope: string;
};

export function adminShellPresentation(urlPathname: string): AdminShellPresentation {
  const pathname = matchedPathname(urlPathname);
  if (pathname === accessPaths.groups || pathname.startsWith(`${accessPaths.groups}/`)) {
    return { activeItem: 'access', navigationScope: accessPaths.groups, contentScrollScope: 'access' };
  }
  if (pathname === agentDiagnosticsHref) {
    return { activeItem: 'agentDiagnostics', contentScrollScope: 'agent-diagnostics' };
  }
  if (pathname === skillSourcesHref) {
    return { activeItem: 'skillSources', contentScrollScope: 'skill-sources' };
  }
  if (pathname === systemSettingsHref) {
    return { activeItem: 'systemSettings', contentScrollScope: 'system-settings' };
  }
  return { activeItem: 'connectors', contentScrollScope: 'connector-inventory' };
}
