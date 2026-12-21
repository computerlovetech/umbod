import type { mount } from 'svelte';
import { createReviewResolver } from '../reviews.js';

export function mountBrowserReview(
  target: HTMLElement, location: Pick<Location, 'href' | 'origin' | 'pathname'>, topLevel: boolean
): ReturnType<typeof mount> | undefined {
  if (topLevel && location.href === location.origin + location.pathname) {
    const resolve = createReviewResolver();
    const render = resolve({ mechanism: 'browser_review', path: location.pathname });
    if (render) return render(target);
  }
  target.textContent = 'This review link is invalid.';
}
