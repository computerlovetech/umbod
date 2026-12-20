import { InternalProvidersRoute } from '../tool-exposure-api';
import { BooleanSettingRoute } from '../system-settings/boolean-setting-route';
import type { FilesystemSettingsAdministration } from '../system-settings/boolean-setting-port';
import { ProviderGroupMappingsRoute } from '../system-settings/provider-group-mappings-route';
import { NamespacesRoute } from '../filesystem/namespaces-route';
import { AgentTokensRoute } from '../agent-tokens/http-route';
import type { AgentTokens } from '../agent-tokens/port';
import { AnalyticsRoute } from '../analytics/http-route';
import { GroupsRoute } from '../groups/http-route';
import { PersonalToolRoute } from '../personal-mcp-servers/tool-route';
import { PersonalServersRoute } from '../personal-mcp-servers/http-route';
import { PersonalServerDiscoveryRoute } from '../personal-mcp-servers/discovery-route';
import { PersonalOAuthSetupRoute } from '../personal-mcp-servers/setup-route';
import { ConnectorCapabilitiesRoute } from '../connector-capabilities-api';
import type { ConnectorConfiguration } from '../connector-configuration';
import { ConnectorConfigurationRoute } from '../connector-configuration-api';
import { DownstreamMcpConnectorsRoute } from '../downstream-mcp-connectors-api';
import { McpSetupRoute } from '../mcp-setup-api.js';
import type { McpSetup } from '../mcp-setup.js';
import { NativeSetupRoute } from '../native-setup/route.js';
import type { NativeSetup } from '../native-setup/port.js';
import { PortableSetupRoute } from '../portable-connectors/portable-setup-route.js';
import type { PortableSetup } from '../portable-connectors/portable-setup-port.js';
import { PortableConnectorsRoute } from '../portable-connectors/http-route';
import type { PortableConnectors } from '../portable-connectors/port';
import { GroupPermissionsApi } from '../group-permissions-api';
import { HttpInstanceConfigurationRoute } from '../instance-configuration-api';
import { McpEndpointSetupRoute } from '../mcp-endpoint-setup-api';
import type { McpEndpointSetup } from '../mcp-endpoint-setup';
import { SkillGrantsRoute } from '../skill-grants/http-route.js';
import type { GroupSkillGrants } from '../skill-grants/port.js';
import { GitHubAppConnectionsRoute } from '../skill-sources/github-app-connections-route.js';
import type { GitHubAppConnections } from '../skill-sources/github-app-connections-port.js';
import type { SkillSourceSetups } from '../skill-sources/setup-port.js';
import { SkillSourceSetupsRoute } from '../skill-sources/setup-route.js';
import { SkillSourcesRoute } from '../skill-sources/http-route';
import type { SkillSources } from '../skill-sources/port';
import type { SkillSourceSync } from '../skill-sources/sync-port.js';
import { browserTransport, type Transport } from './transport';
import { ConnectorPublicationRoute } from '../connector-publication-api';
import type { ConnectorPublication } from '../connector-publication';

import type { ConnectorInventory } from '../connector-inventory';
import { ConnectorInventoryRoute } from '../connector-inventory-api';

export class AdminApi {
  readonly inventory: ConnectorInventory;
  readonly publication: ConnectorPublication;
  readonly namespaces: NamespacesRoute;
  readonly internalProviders: InternalProvidersRoute;
  readonly filesystemSettings: FilesystemSettingsAdministration;
  readonly portableConnectorSettings: BooleanSettingRoute;
  readonly providerGroupMappings: ProviderGroupMappingsRoute;
  readonly agentTokens: AgentTokens;
  readonly analytics: AnalyticsRoute;
  readonly groups: GroupsRoute;
  readonly personalTools: PersonalToolRoute;
  readonly personalServers: PersonalServersRoute;
  readonly personalServerDiscovery: PersonalServerDiscoveryRoute;
  readonly personalOAuthSetup: PersonalOAuthSetupRoute;
  readonly capabilities: ConnectorCapabilitiesRoute;
  readonly configuration: ConnectorConfiguration;
  readonly groupPermissions: GroupPermissionsApi;
  readonly instanceConfiguration: HttpInstanceConfigurationRoute;
  readonly downstreamMcpConnectors: DownstreamMcpConnectorsRoute;
  readonly portableConnectors: PortableConnectors;
  readonly mcpSetup: McpSetup;
  readonly nativeSetup: NativeSetup;
  readonly portableSetup: PortableSetup;
  readonly mcpEndpointSetup: McpEndpointSetup;
  readonly gitHubAppConnections: GitHubAppConnections;
  readonly skillSourceSetups: SkillSourceSetups;
  readonly skillSources: SkillSources & SkillSourceSync;
  readonly skillGrants: GroupSkillGrants;

  constructor(transport: Transport) {
    this.namespaces = new NamespacesRoute(transport);
    this.internalProviders = new InternalProvidersRoute(transport);
    this.filesystemSettings = {
      approval: new BooleanSettingRoute(transport, 'filesystem'),
      mcp: new BooleanSettingRoute(transport, 'filesystem-mcp')
    };
    this.portableConnectorSettings = new BooleanSettingRoute(transport, 'portable-connectors');
    this.providerGroupMappings = new ProviderGroupMappingsRoute(transport);
    this.agentTokens = new AgentTokensRoute(transport);
    this.analytics = new AnalyticsRoute(transport);
    this.groups = new GroupsRoute(transport);
    this.inventory = new ConnectorInventoryRoute(transport);
    this.personalTools = new PersonalToolRoute(transport);
    this.personalServers = new PersonalServersRoute(transport, this.inventory);
    this.personalServerDiscovery = new PersonalServerDiscoveryRoute(transport);
    this.personalOAuthSetup = new PersonalOAuthSetupRoute(transport);
    this.publication = new ConnectorPublicationRoute(transport);
    this.capabilities = new ConnectorCapabilitiesRoute(transport);
    this.groupPermissions = new GroupPermissionsApi(transport, this.groups);
    this.instanceConfiguration = new HttpInstanceConfigurationRoute(transport);
    this.downstreamMcpConnectors = new DownstreamMcpConnectorsRoute(transport, this.inventory);
    this.configuration = new ConnectorConfigurationRoute(transport, this.downstreamMcpConnectors);
    this.portableConnectors = new PortableConnectorsRoute(transport, this.configuration.portable, this.capabilities, this.publication, this.inventory);
    this.mcpSetup = new McpSetupRoute(transport);
    this.nativeSetup = new NativeSetupRoute(transport);
    this.portableSetup = new PortableSetupRoute(transport);
    this.mcpEndpointSetup = new McpEndpointSetupRoute(transport);
    this.gitHubAppConnections = new GitHubAppConnectionsRoute(transport);
    this.skillSourceSetups = new SkillSourceSetupsRoute(transport);
    this.skillSources = new SkillSourcesRoute(transport);
    this.skillGrants = new SkillGrantsRoute(transport);
  }
}

export function adminApi(request: typeof fetch = globalThis.fetch): AdminApi {
  return new AdminApi(browserTransport({ fetch: request }));
}
