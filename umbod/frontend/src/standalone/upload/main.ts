import { App } from '@modelcontextprotocol/ext-apps';
import { connect } from './host.js';

const root = document.querySelector('main');
if (root && window.parent !== window) {
  void connect(root, new App({ name: 'Umbod connector upload', version: '1.0.0' }, {}, { strict: true, autoResize: true }));
} else if (root) {
  root.textContent = 'Open this upload in your MCP client.';
}
