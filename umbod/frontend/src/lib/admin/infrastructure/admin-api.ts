import { BooleanSettingRoute } from '../system-settings/boolean-setting-route';
import type { FilesystemSettingsAdministration } from '../system-settings/boolean-setting-port';
import { ProviderGroupMappingsRoute } from '../system-settings/provider-group-mappings-route';
import { NamespacesRoute } from '../filesystem/namespaces-route';
import { PermissionUsersRoute } from '../permission-users-api';
import type { PermissionUserDirectory } from '../permission-users';
import type { GroupTargetGrants, PermissionTargets } from '../permission-targets';
import { PermissionTargetsRoute } from '../permission-targets-api';
import { AgentTokensRoute } from '../agent-tokens/http-route';
import type { AgentTokens } from '../agent-tokens/port';
import { GroupsRoute } from '../groups/http-route';
import { PersonalToolRoute } from '../personal-mcp-servers/tool-route';
import { PersonalServersRoute } from '../personal-mcp-servers/http-route';
import { PersonalServerDiscoveryRoute } from '../personal-mcp-servers/discovery-route';
import { ConnectorCapabilitiesRoute } from '../connector-capabilities-api';
import type { ConnectorConfiguration } from '../connector-configuration';
import { ConnectorConfigurationRoute } from '../connector-configuration-api';
import { DownstreamMcpConnectorsRoute } from '../downstream-mcp-connectors-api';
import { McpSetupRoute } from '../mcp-setup-api.js';
import type { McpSetup } from '../mcp-setup.js';
import { SdkSetupRoute } from '../sdk-connectors/sdk-setup-route.js';
import type { SdkSetup } from '../sdk-connectors/sdk-setup-port.js';
import { SdkConnectorsRoute } from '../sdk-connectors/http-route';
import type { SdkConnectors } from '../sdk-connectors/port';
import { GroupPermissionsRoute } from '../group-permissions-api';
import { HttpInstanceConfigurationRoute } from '../instance-configuration-api';
import { McpEndpointSetupRoute } from '../mcp-endpoint-setup-api';
import type { McpEndpointSetup } from '../mcp-endpoint-setup';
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
  readonly filesystemSettings: FilesystemSettingsAdministration;
  readonly sdkConnectorSettings: BooleanSettingRoute;
  readonly providerGroupMappings: ProviderGroupMappingsRoute;
  readonly agentTokens: AgentTokens;
  readonly permissionUsers: PermissionUserDirectory;
  readonly permissionTargets: PermissionTargets & GroupTargetGrants;
  readonly groups: GroupsRoute;
  readonly personalTools: PersonalToolRoute;
  readonly personalServers: PersonalServersRoute;
  readonly personalServerDiscovery: PersonalServerDiscoveryRoute;
  readonly capabilities: ConnectorCapabilitiesRoute;
  readonly configuration: ConnectorConfiguration;
  readonly groupPermissions: GroupPermissionsRoute;
  readonly instanceConfiguration: HttpInstanceConfigurationRoute;
  readonly downstreamMcpConnectors: DownstreamMcpConnectorsRoute;
  readonly sdkConnectors: SdkConnectors;
  readonly mcpSetup: McpSetup;
  readonly sdkSetup: SdkSetup;
  readonly mcpEndpointSetup: McpEndpointSetup;
  readonly gitHubAppConnections: GitHubAppConnections;
  readonly skillSourceSetups: SkillSourceSetups;
  readonly skillSources: SkillSources & SkillSourceSync;

  constructor(transport: Transport) {
    this.namespaces = new NamespacesRoute(transport);
    this.filesystemSettings = {
      approval: new BooleanSettingRoute(transport, 'filesystem'),
      mcp: new BooleanSettingRoute(transport, 'filesystem-mcp')
    };
    this.sdkConnectorSettings = new BooleanSettingRoute(transport, 'sdk-connectors');
    this.providerGroupMappings = new ProviderGroupMappingsRoute(transport);
    this.agentTokens = new AgentTokensRoute(transport);
    this.permissionUsers = new PermissionUsersRoute(transport);
    this.permissionTargets = new PermissionTargetsRoute(transport);
    this.groups = new GroupsRoute(transport);
    this.inventory = new ConnectorInventoryRoute(transport);
    this.personalTools = new PersonalToolRoute(transport);
    this.personalServers = new PersonalServersRoute(transport);
    this.personalServerDiscovery = new PersonalServerDiscoveryRoute(transport);
    this.publication = new ConnectorPublicationRoute(transport);
    this.capabilities = new ConnectorCapabilitiesRoute(transport);
    this.groupPermissions = new GroupPermissionsRoute(transport);
    this.instanceConfiguration = new HttpInstanceConfigurationRoute(transport);
    this.downstreamMcpConnectors = new DownstreamMcpConnectorsRoute(transport, this.inventory);
    this.configuration = new ConnectorConfigurationRoute(transport, this.downstreamMcpConnectors);
    this.sdkConnectors = new SdkConnectorsRoute(transport, this.configuration.sdk, this.capabilities, this.publication, this.inventory);
    this.mcpSetup = new McpSetupRoute(transport);
    this.sdkSetup = new SdkSetupRoute(transport);
    this.mcpEndpointSetup = new McpEndpointSetupRoute(transport);
    this.gitHubAppConnections = new GitHubAppConnectionsRoute(transport);
    this.skillSourceSetups = new SkillSourceSetupsRoute(transport);
    this.skillSources = new SkillSourcesRoute(transport);
  }
}

export function adminApi(request: typeof fetch = globalThis.fetch): AdminApi {
  return new AdminApi(browserTransport({ fetch: request }));
}
