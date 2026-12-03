import { matchedPathname, participatesInWorkspaceNavigation } from './navigation';

export type SidebarTransition = 'forward' | 'backward' | null;

function isAdministration(pathname: string): boolean {
  return pathname === '/admin' || pathname.startsWith('/admin/');
}

export class WorkspaceNavigationHistory {
  #returnHref = $state('/dashboard');
  #transition = $state<SidebarTransition>(null);
  #shallowNavigation = $state.raw<Promise<void> | null>(null);
  readonly #origin: string;

  constructor(initialUrl: URL, successful: boolean) {
    this.#origin = initialUrl.origin;
    this.completeNavigation(initialUrl, successful);
  }

  get returnHref(): string {
    return this.#returnHref;
  }

  get transition(): SidebarTransition {
    return this.#transition;
  }

  noteShallowNavigation(complete: Promise<void>): void {
    this.#shallowNavigation = complete;
  }

  isShallowNavigation(complete: Promise<void> | null): boolean {
    return complete !== null && this.#shallowNavigation === complete;
  }

  startNavigation = (from: URL | null, to: URL | null, sourceSuccessful: boolean): void => {
    this.#transition = null;
    if (from !== null) this.completeNavigation(from, sourceSuccessful);
    if (!sourceSuccessful || from === null || to === null || from.origin !== this.#origin || to.origin !== this.#origin) return;
    const sourcePath = matchedPathname(from.pathname);
    const destinationPath = matchedPathname(to.pathname);
    if (!participatesInWorkspaceNavigation(sourcePath) || !participatesInWorkspaceNavigation(destinationPath)) return;
    if (isAdministration(sourcePath) === isAdministration(destinationPath)) return;
    this.#transition = isAdministration(destinationPath) ? 'forward' : 'backward';
  };

  completeNavigation = (url: URL, successful: boolean): void => {
    if (!successful) {
      this.#transition = null;
      return;
    }
    const pathname = matchedPathname(url.pathname);
    if (url.origin !== this.#origin || !participatesInWorkspaceNavigation(pathname) || isAdministration(pathname)) return;
    this.#returnHref = `${url.pathname}${url.search}${url.hash}`;
  };
}
