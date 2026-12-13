import { FilesystemSettingsRoute } from '../system-settings/filesystem-settings-route';
import { PortableConnectorSettingsRoute } from '../system-settings/portable-connector-settings-route';
import { ProviderGroupMappingsRoute } from '../system-settings/provider-group-mappings-route';
import { NamespacesRoute } from '../filesystem/namespaces-route';
import { AgentTokensRoute } from '../agent-tokens/http-route';
import type { AgentTokens } from '../agent-tokens/port';
import { AnalyticsRoute } from '../analytics/http-route';
import { GroupsRoute } from '../groups/http-route';
import { PersonalServersRoute } from '../personal-mcp-servers/http-route';
import { PersonalServerDiscoveryRoute } from '../personal-mcp-servers/discovery-route';
import { PersonalOAuthSetupRoute } from '../personal-mcp-servers/setup-route';
import { CapabilityDescriptionsRoute } from '../capability-descriptions-api';
import { ConnectorsApi } from '../connectors-api';
import { DownstreamMcpConnectorsRoute } from '../downstream-mcp-connectors-api';
import { McpSetupRoute } from '../mcp-setup-api.js';
import type { McpSetup } from '../mcp-setup.js';
import { NativeSetupRoute } from '../native-setup/route.js';
import type { NativeSetup } from '../native-setup/port.js';
import { HttpSetupRoute } from '../portable-connectors/http-setup-route.js';
import type { HttpSetup } from '../portable-connectors/http-setup-port.js';
import { PortableConnectorsRoute } from '../portable-connectors/http-route';
import type { PortableConnectors } from '../portable-connectors/port';
import { GroupPermissionsApi } from '../group-permissions-api';
import { HttpInstanceConfigurationRoute } from '../instance-configuration-api';
import { OpenApiConnectorsApi } from '../openapi-connectors-api';
import { McpEndpointSetupRoute } from '../mcp-endpoint-setup-api';
import type { McpEndpointSetup } from '../mcp-endpoint-setup';
import { SkillGrantsRoute } from '../skill-grants/http-route.js';
import type { GroupSkillGrants } from '../skill-grants/port.js';
import { GitHubAppConnectionsRoute } from '../skill-sources/github-app-connections-route.js';
import type { GitHubAppConnections } from '../skill-sources/github-app-connections-port.js';
import { SkillSourcesRoute } from '../skill-sources/http-route';
import type { SkillSources } from '../skill-sources/port';
import type { SkillSourceSync } from '../skill-sources/sync-port.js';
import { browserTransport, type Transport } from './transport';


export class AdminApi {
  readonly namespaces: NamespacesRoute;
  readonly filesystemSettings: FilesystemSettingsRoute;
  readonly portableConnectorSettings: PortableConnectorSettingsRoute;
  readonly providerGroupMappings: ProviderGroupMappingsRoute;
  readonly agentTokens: AgentTokens;
  readonly analytics: AnalyticsRoute;
  readonly groups: GroupsRoute;
  readonly personalServers: PersonalServersRoute;
  readonly personalServerDiscovery: PersonalServerDiscoveryRoute;
  readonly personalOAuthSetup: PersonalOAuthSetupRoute;
  readonly capabilityDescriptions: CapabilityDescriptionsRoute;
  readonly connectors: ConnectorsApi;
  readonly groupPermissions: GroupPermissionsApi;
  readonly instanceConfiguration: HttpInstanceConfigurationRoute;
  readonly downstreamMcpConnectors: DownstreamMcpConnectorsRoute;
  readonly portableConnectors: PortableConnectors;
  readonly mcpSetup: McpSetup;
  readonly nativeSetup: NativeSetup;
  readonly httpSetup: HttpSetup;
  readonly openApiConnectors: OpenApiConnectorsApi;
  readonly mcpEndpointSetup: McpEndpointSetup;
  readonly gitHubAppConnections: GitHubAppConnections;
  readonly skillSources: SkillSources & SkillSourceSync;
  readonly skillGrants: GroupSkillGrants;

  constructor(transport: Transport) {
    this.namespaces = new NamespacesRoute(transport);
    this.filesystemSettings = new FilesystemSettingsRoute(transport);
    this.portableConnectorSettings = new PortableConnectorSettingsRoute(transport);
    this.providerGroupMappings = new ProviderGroupMappingsRoute(transport);
    this.agentTokens = new AgentTokensRoute(transport);
    this.analytics = new AnalyticsRoute(transport);
    this.groups = new GroupsRoute(transport);
    this.personalServers = new PersonalServersRoute(transport);
    this.personalServerDiscovery = new PersonalServerDiscoveryRoute(transport);
    this.personalOAuthSetup = new PersonalOAuthSetupRoute(transport);
    this.capabilityDescriptions = new CapabilityDescriptionsRoute(transport);
    this.connectors = new ConnectorsApi(transport);
    this.groupPermissions = new GroupPermissionsApi(transport, this.groups);
    this.instanceConfiguration = new HttpInstanceConfigurationRoute(transport);
    this.downstreamMcpConnectors = new DownstreamMcpConnectorsRoute(transport);
    this.portableConnectors = new PortableConnectorsRoute(transport);
    this.mcpSetup = new McpSetupRoute(transport);
    this.nativeSetup = new NativeSetupRoute(transport);
    this.httpSetup = new HttpSetupRoute(transport);
    this.openApiConnectors = new OpenApiConnectorsApi(transport);
    this.mcpEndpointSetup = new McpEndpointSetupRoute(transport);
    this.gitHubAppConnections = new GitHubAppConnectionsRoute(transport);
    this.skillSources = new SkillSourcesRoute(transport);
    this.skillGrants = new SkillGrantsRoute(transport);
  }
}

export function adminApi(request: typeof fetch = globalThis.fetch): AdminApi {
  return new AdminApi(browserTransport({ fetch: request }));
}
