import { publicConfigurationProvider } from './public-configuration';
import { HttpTransport, type BrowserTransportConfig, type Transport } from './http-transport.js';

export * from './http-transport.js';

export function browserTransport(config: BrowserTransportConfig = {}): Transport {
  return new HttpTransport({ ...config, configuration: config.configuration ?? publicConfigurationProvider });
}
