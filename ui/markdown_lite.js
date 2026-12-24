/* PrismDock safe Markdown subset for untrusted store text (plugin catalog `description_md`).
 *
 * Rules (P-11 #1): escape the WHOLE input as HTML first, then render a small subset on the
 * escaped text only: headings, paragraphs, lists, bold, inline code, links. Links must be
 * https:// and are opened by the host in the system browser (data-ext-url, rel=noopener
 * noreferrer). Images and raw HTML are never rendered. Input over 8000 characters is cut
 * with a notice. Works as a classic browser script and under node (tests/js).
 */
(function (root) {
  'use strict';

  const MAX_CHARS = 8000;

  function escapeText(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  // Runs on already-escaped text, so quotes / angle brackets can only appear as entities.
  function isSafeHref(escapedUrl) {
    return /^https:\/\/[A-Za-z0-9.-]+(:\d{1,5})?([/?#][^\s`<>]*)?$/.test(escapedUrl);
  }

  function renderLinksAndBold(seg) {
    let out = seg;
    out = out.replace(/\*\*([^*\n][^\n]*?)\*\*/g, '<strong>$1</strong>');
    out = out.replace(/__([^_\n][^\n]*?)__/g, '<strong>$1</strong>');
    // Images are never loaded: keep only the alt text
    out = out.replace(/!\[([^\]\n]{0,200})\]\(([^)\s]{0,2048})\)/g, (_m, alt) => alt);
    out = out.replace(/\[([^\]\n]{1,200})\]\(([^)\s]{1,2048})\)/g, (_m, label, url) => {
      if (!isSafeHref(url)) return label;
      return `<a class="md-link" href="${url}" data-ext-url="${url}" target="_blank" rel="noopener noreferrer">${label}</a>`;
    });
    return out;
  }

  function renderInline(escapedLine) {
    // Inline code first, so nothing inside backticks is formatted
    const parts = escapedLine.split(/(`[^`\n]{1,500}`)/g);
    return parts
      .map((part) => {
        if (part.length > 2 && part.startsWith('`') && part.endsWith('`')) {
          return `<code>${part.slice(1, -1)}</code>`;
        }
        return renderLinksAndBold(part);
      })
      .join('');
  }

  function render(markdown, opts = {}) {
    const max = Number(opts.maxChars) > 0 ? Number(opts.maxChars) : MAX_CHARS;
    let src = typeof markdown === 'string' ? markdown : '';
    src = src.replace(/\r\n?/g, '\n').replace(/\u0000/g, '');
    let truncated = Boolean(opts.truncated);
    if (src.length > max) {
      src = src.slice(0, max);
      truncated = true;
    }
    const lines = escapeText(src).split('\n');
    const html = [];
    let para = [];
    let list = null; // { tag: 'ul' | 'ol', items: [] }

    const flushPara = () => {
      if (para.length) html.push(`<p>${para.map(renderInline).join('<br>')}</p>`);
      para = [];
    };
    const flushList = () => {
      if (list) html.push(`<${list.tag}>${list.items.map((it) => `<li>${renderInline(it)}</li>`).join('')}</${list.tag}>`);
      list = null;
    };

    for (const raw of lines) {
      const line = raw.replace(/\s+$/, '');
      if (!line.trim()) {
        flushPara();
        flushList();
        continue;
      }
      const h = /^(#{1,6})\s+(.+)$/.exec(line);
      if (h) {
        flushPara();
        flushList();
        const level = Math.min(6, h[1].length + 3);
        html.push(`<h${level} class="md-h">${renderInline(h[2].replace(/\s+#+$/, ''))}</h${level}>`);
        continue;
      }
      const ul = /^\s{0,6}[-*+]\s+(.+)$/.exec(line);
      const ol = /^\s{0,6}\d{1,4}[.)]\s+(.+)$/.exec(line);
      if (ul || ol) {
        flushPara();
        const tag = ul ? 'ul' : 'ol';
        if (!list || list.tag !== tag) {
          flushList();
          list = { tag, items: [] };
        }
        list.items.push((ul || ol)[1]);
        continue;
      }
      flushList();
      para.push(line.trim());
    }
    flushPara();
    flushList();
    if (truncated) {
      html.push(`<p class="md-truncated">介绍过长，已截断显示前 ${max} 字。</p>`);
    }
    return html.join('');
  }

  root.PrismMarkdownLite = { render, escapeText, isSafeHref, MAX_CHARS };
})(typeof window !== 'undefined' ? window : globalThis);
