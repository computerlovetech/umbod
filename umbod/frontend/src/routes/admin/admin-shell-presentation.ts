import { accessPaths } from '#lib/workspace/access-navigation.js';
import { agentDiagnosticsHref, matchedPathname, skillSourcesHref, systemSettingsHref } from '#lib/workspace/navigation.js';

type AdminShellPresentation = {
  activeItem: 'connectors' | 'skillSources' | 'access' | 'insights' | 'agentDiagnostics' | 'systemSettings';
  contentWidth: 'default' | 'wide';
  navigationScope?: string;
  contentScrollScope: string;
};

const insightsPath = '/admin/insights';

export function adminShellPresentation(urlPathname: string): AdminShellPresentation {
  const pathname = matchedPathname(urlPathname);
  if (pathname === accessPaths.groups || pathname.startsWith(`${accessPaths.groups}/`)) {
    return { activeItem: 'access', contentWidth: 'wide', navigationScope: accessPaths.groups, contentScrollScope: 'access' };
  }
  if (pathname === agentDiagnosticsHref) {
    return { activeItem: 'agentDiagnostics', contentWidth: 'wide', navigationScope: insightsPath, contentScrollScope: 'agent-insights' };
  }
  if (pathname === insightsPath || pathname.startsWith(`${insightsPath}/`)) {
    return { activeItem: 'insights', contentWidth: 'wide', navigationScope: insightsPath, contentScrollScope: 'agent-insights' };
  }
  if (pathname === skillSourcesHref) {
    return { activeItem: 'skillSources', contentWidth: 'wide', contentScrollScope: 'skill-sources' };
  }
  if (pathname === systemSettingsHref) {
    return { activeItem: 'systemSettings', contentWidth: 'wide', contentScrollScope: 'system-settings' };
  }
  const standaloneConnectorPage = /^\/admin\/(?:connectors\/[^/]+\/configuration|openapi-connectors\/[^/]+)$/.test(pathname);
  return standaloneConnectorPage
    ? { activeItem: 'connectors', contentWidth: 'default', contentScrollScope: 'standalone-connector' }
    : { activeItem: 'connectors', contentWidth: 'wide', contentScrollScope: 'connector-inventory' };
}
