import DOMPurify from 'dompurify';
import MarkdownIt, { type Token } from 'markdown-it';
import hljs from 'highlight.js/lib/core';
import typescript from 'highlight.js/lib/languages/typescript';
import javascript from 'highlight.js/lib/languages/javascript';
import json from 'highlight.js/lib/languages/json';
import python from 'highlight.js/lib/languages/python';
import bash from 'highlight.js/lib/languages/bash';
import yaml from 'highlight.js/lib/languages/yaml';
import css from 'highlight.js/lib/languages/css';
import xml from 'highlight.js/lib/languages/xml';
import sql from 'highlight.js/lib/languages/sql';
import markdownGrammar from 'highlight.js/lib/languages/markdown';
import plaintext from 'highlight.js/lib/languages/plaintext';

const markdownLinkPattern = /^(?:https?:\/\/|mailto:)/i;

for (const [name, grammar] of Object.entries({ typescript, javascript, json, python, bash, yaml, css, xml, sql, markdown: markdownGrammar, plaintext })) {
  hljs.registerLanguage(name, grammar);
}

function markdownBody(content: string): string {
  return content.replace(/^\uFEFF?---[ \t]*\r?\n(?:[^\n]*\n)*?(?:---|\.\.\.)[ \t]*\r?(?:\n|$)/, '');
}

export function renderMarkdown(content: string): string {
  let highlightedCharacters = 0;
  let diagrams = 0;
  const renderer = new MarkdownIt({ html: false, linkify: false, typographer: false });
  renderer.validateLink = (url: string): boolean => markdownLinkPattern.test(url);
  renderer.renderer.rules.image = (tokens: Token[], index: number): string => renderer.utils.escapeHtml(tokens[index].content);
  renderer.core.ruler.push('table-alignment', ({ tokens }): void => {
    for (const token of tokens) {
      if (token.type !== 'th_open' && token.type !== 'td_open') continue;
      const alignment = token.attrGet('style');
      if (alignment === 'text-align:left' || alignment === 'text-align:center' || alignment === 'text-align:right') {
        token.attrs = [['class', `markdown-align-${alignment.slice('text-align:'.length)}`]];
      }
    }
  });
  renderer.renderer.rules.fence = (tokens: Token[], index: number): string => {
    const token = tokens[index];
    const language = token.info.trim().split(/\s+/)[0].toLowerCase();
    const escaped = renderer.utils.escapeHtml(token.content);
    if (language === 'mermaid' && ++diagrams <= 8) {
      return '<div class="mermaid-diagram" data-mermaid><pre><code>' + escaped + '</code></pre></div>\n';
    }
    if (language !== 'mermaid' && hljs.getLanguage(language) && token.content.length <= 20000 && highlightedCharacters + token.content.length <= 100000) {
      highlightedCharacters += token.content.length;
      try {
        return '<pre><code class="hljs">' + hljs.highlight(token.content, { language, ignoreIllegals: true }).value + '</code></pre>\n';
      } catch {
        return '<pre><code>' + escaped + '</code></pre>\n';
      }
    }
    return '<pre><code>' + escaped + '</code></pre>\n';
  };
  return renderer.render(markdownBody(content));
}

export function renderMarkdownFragment(content: string): DocumentFragment {
  return DOMPurify.sanitize(renderMarkdown(content), {
    ALLOWED_TAGS: ['a', 'blockquote', 'br', 'code', 'div', 'em', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr', 'li', 'ol', 'p', 'pre', 's', 'span', 'strong', 'table', 'tbody', 'td', 'th', 'thead', 'tr', 'ul'],
    ALLOWED_ATTR: ['class', 'data-mermaid', 'href', 'start', 'title'],
    ADD_URI_SAFE_ATTR: ['start'],
    ALLOWED_URI_REGEXP: markdownLinkPattern,
    ALLOW_DATA_ATTR: false,
    ALLOW_ARIA_ATTR: false,
    RETURN_DOM_FRAGMENT: true
  }) ?? document.createDocumentFragment();
}
