import '#lib/styles/theme.css';
import '../surface.css';
import { mountBrowserReview } from './route.js';

const root = document.querySelector('main');
if (root) mountBrowserReview(root, location, window.top === window);
