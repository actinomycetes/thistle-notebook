// Safe Markdown renderer for mobile & iPad using marked + DOMPurify.
// Wraps wide tables in horizontally scrollable containers with a one-tap TSV copy button,
// adds Copy buttons to code blocks, and supports collapsible <think> reasoning traces.

import { h, copyText, toast } from './util.js';

function tableToTsv(table) {
  const rows = [...table.querySelectorAll('tr')].map(tr =>
    [...tr.querySelectorAll('th, td')]
      .map(cell => cell.textContent.replace(/\s+/g, ' ').trim())
      .join('\t'),
  );
  return rows.join('\n');
}

export function renderMarkdown(text) {
  const raw = String(text || '');
  const el = document.createElement('div');
  el.className = 'md';

  if (window.marked && window.DOMPurify) {
    // Collapsible reasoning traces from models that emit <think>...</think>
    const src = raw.replace(
      /<think>([\s\S]*?)(<\/think>|$)/g,
      (_, t) => `\n<details class="think"><summary>Model reasoning</summary>\n\n${t.trim()}\n\n</details>\n`,
    );
    const rawHtml = window.marked.parse(src, { gfm: true, breaks: true });
    el.innerHTML = window.DOMPurify.sanitize(rawHtml, {
      ADD_TAGS: ['details', 'summary'],
      FORBID_ATTR: ['style'],
      ALLOW_DATA_ATTR: false,
    });
  } else {
    el.textContent = raw;
    return el;
  }

  // Open external links safely in a new tab
  el.querySelectorAll('a[href]').forEach(a => {
    const href = (a.getAttribute('href') || '').trim();
    if (/^https?:\/\//i.test(href)) {
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
    } else {
      // Strip non-http(s) links to plain text
      const span = document.createElement('span');
      span.textContent = a.textContent;
      a.replaceWith(span);
    }
  });

  // Wrap tables so wide plasmid/primer/protocol tables scroll cleanly on phones and iPads
  el.querySelectorAll('table').forEach(table => {
    const wrap = h('div', { class: 'md-table-card' });
    const bar = h('div', { class: 'md-table-bar' },
      h('span', { class: 'md-table-hint' }, 'Swipe table to view all columns'),
      h('button', {
        type: 'button',
        class: 'md-mini-btn',
        onclick: async () => {
          const ok = await copyText(tableToTsv(table));
          toast(ok ? 'Table copied (paste into Notes or Excel)' : 'Could not copy table', !ok);
        },
      }, 'Copy table'),
    );
    const scroller = h('div', { class: 'md-table-scroll' });
    table.replaceWith(wrap);
    scroller.append(table);
    wrap.append(bar, scroller);
  });

  // Add copy button to fenced code blocks
  el.querySelectorAll('pre').forEach(pre => {
    const code = pre.querySelector('code');
    if (!code) return;
    const card = h('div', { class: 'md-code-card' });
    const btn = h('button', {
      type: 'button',
      class: 'md-code-copy',
      'aria-label': 'Copy code',
      onclick: async () => {
        const ok = await copyText(code.textContent || '');
        toast(ok ? 'Copied snippet' : 'Could not copy snippet', !ok);
      },
    }, 'Copy');
    pre.replaceWith(card);
    card.append(btn, pre);
  });

  return el;
}
