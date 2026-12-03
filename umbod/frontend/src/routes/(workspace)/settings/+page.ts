import { redirect } from '@sveltejs/kit';
import type { PageLoad } from './$types';

type SettingsLoadEvent = Pick<Parameters<PageLoad>[0], 'parent' | 'url'>;

export async function load({ parent, url }: SettingsLoadEvent): Promise<void> {
  const { settings } = (await parent()).sessionPresentation;
  if (settings.kind === 'direct') redirect(307, `${settings.href}${url.search}${new URL(url.href).hash}`);
}
