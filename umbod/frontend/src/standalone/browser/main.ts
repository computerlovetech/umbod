import { mount } from 'svelte';
import DeletionReview from '../../lib/components/deletion-review/DeletionReview.svelte';
import '#lib/styles/theme.css';
import '../surface.css';
import { browserInteractionId } from './route.js';

const root = document.querySelector('main');
if (root) {
  const interactionId = browserInteractionId(location);
  if (interactionId && window.top === window) {
    mount(DeletionReview, { target: root, props: { interactionId, mechanism: 'browser_review' } });
  } else {
    root.textContent = 'This review link is invalid.';
  }
}
