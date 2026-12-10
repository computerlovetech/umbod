import { dev } from '$app/env';
import { z } from 'zod';
import { previewConfigurationSchema } from '#lib/files/preview/configuration.js';
import { hasAsciiControlCharacters } from '#lib/text-validation.js';

const publicBaseSchema = z.string().refine((value) => {
  if (value.startsWith('/') && !value.startsWith('//')) return !value.includes('?') && !value.includes('#');
  try {
    const url = new URL(value);
    return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password && !url.search && !url.hash;
  } catch { return false; }
}, 'Expected a same-origin path or HTTP URL');

export const logoutConfigurationSchema = z.object({
  auth0Domain: z.string().max(253).regex(/^(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$/),
  clientId: z.string().min(1).max(256).refine((value): boolean => !/\s/.test(value) && !hasAsciiControlCharacters(value)),
  returnTo: z.string().regex(/^https:\/\/[^\s/?#@]+\/signed-out\.html$/).refine((value) => {
    try {
      const url = new URL(value);
      return url.protocol === 'https:' && !url.username && !url.password && !url.search && !url.hash && url.pathname === '/signed-out.html' && !/[\s\\]/.test(value) && !hasAsciiControlCharacters(value);
    } catch { return false; }
  }, 'Expected the fixed HTTPS signed-out page')
}).strict();
export type LogoutConfiguration = z.infer<typeof logoutConfigurationSchema>;

const browserSkillZipUrl = z.url().regex(/^https:\/\/[^@/?#\s\\]+\/[^?#\s\\]+\.zip$/iu)
  .refine((value): boolean => !hasAsciiControlCharacters(value));

export const publicConfigurationSchema = z.object({
  mode: z.enum(['local', 'configured']).optional(),
  filesystemPreviewMaxBytes: previewConfigurationSchema.shape.filesystemPreviewMaxBytes.default(1048576),
  apiBaseUrl: publicBaseSchema,
  mcpBaseUrl: publicBaseSchema,
  browserSkillZipUrl: browserSkillZipUrl.optional().catch(undefined),
  logout: logoutConfigurationSchema.nullable().optional()
});
export type PublicConfiguration = z.infer<typeof publicConfigurationSchema>;

export interface PublicConfigurationProvider {
  get(): Promise<PublicConfiguration>;
}

export class InMemoryPublicConfigurationProvider implements PublicConfigurationProvider {
  constructor(private readonly configuration: z.input<typeof publicConfigurationSchema>) {}
  async get(): Promise<PublicConfiguration> { return publicConfigurationSchema.parse(this.configuration); }
}

export class BrowserPublicConfigurationProvider implements PublicConfigurationProvider {
  private pending: Promise<PublicConfiguration> | undefined;
  constructor(private readonly request: typeof fetch) {}
  get(): Promise<PublicConfiguration> {
    this.pending ??= this.load().catch((cause: unknown) => { this.pending = undefined; throw cause; });
    return this.pending;
  }
  private async load(): Promise<PublicConfiguration> {
    const response = await this.request('/app-config.json', { credentials: 'same-origin', cache: 'no-store' });
    if (response.status === 404 && dev) return publicConfigurationSchema.parse({ apiBaseUrl: '/api', mcpBaseUrl: 'http://localhost:8011' });
    if (!response.ok) throw new Error('Public application configuration could not be loaded');
    return publicConfigurationSchema.parse(await response.json());
  }
}

export const publicConfigurationProvider: PublicConfigurationProvider = new BrowserPublicConfigurationProvider((input, init) => globalThis.fetch(input, init));
