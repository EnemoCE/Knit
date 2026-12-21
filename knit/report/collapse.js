// SPDX-License-Identifier: AGPL-3.0-only
// Only decorate Chainlit's rendered Markdown. Keep React's nodes and copy payload intact.
(() => {
  const selector = '[data-step-type="assistant_message"] .message-content .prose';
  const style = document.createElement('style');
  style.textContent = `
    .knit-fold-controls {display:flex;gap:14px;font-size:13px;margin:6px 0}
    .knit-fold-controls button {cursor:pointer;color:inherit;opacity:.8}
    .knit-fold-controls button:hover {text-decoration:underline}
    .prose [data-knit-toggle] {cursor:pointer}
    .prose [data-knit-toggle]::before {content:'▸';display:inline-block;width:1em;font-size:.8em}
    .prose [data-knit-toggle][aria-expanded=true]::before {content:'▾'}
    .prose [data-knit-folded] {display:none!important}
    .prose a[href^="#knit-cite-"] {font-size:.87em;color:#7765ee;white-space:nowrap}
    ::highlight(knit-quote) {color:#302713;background-color:#ffdf75}
  `;
  document.head.append(style);
  const choices = new WeakMap();

  function sections(body) {
    const titles = Array.from(body.querySelectorAll(':scope > h2'));
    if (titles.length < 3) return [];
    const sources = Array.from(body.querySelectorAll(':scope > h3')).at(-1);
    if (sources?.textContent === 'Источники' && body.querySelector('a[href^="#knit-cite-"]')) {
      titles.push(sources);
    }
    return titles;
  }

  function expand(title, open, manual = true) {
    if (manual) choices.set(title, open);
    title.setAttribute('aria-expanded', String(open));
    for (let item = title.nextElementSibling; item && !item.hasAttribute('data-knit-toggle');
         item = item.nextElementSibling) {
      item.toggleAttribute('data-knit-folded', !open);
    }
  }

  function refresh() {
    const bodies = document.querySelectorAll(selector);
    for (const body of bodies) {
      const titles = sections(body);
      if (!titles.length) continue;
      const content = body.closest('.message-content');
      if (!content.previousElementSibling?.classList.contains('knit-fold-controls')) {
        const bar = document.createElement('div');
        bar.className = 'knit-fold-controls';
        for (const open of [true, false]) {
          const button = document.createElement('button');
          button.type = 'button';
          button.textContent = open ? 'Развернуть всё' : 'Свернуть всё';
          button.onclick = () => {
            const current = content.querySelector('.prose');
            if (current) sections(current).forEach(title => expand(title, open));
          };
          bar.append(button);
        }
        content.before(bar);
      }
      for (const title of titles) {
        if (title.hasAttribute('data-knit-toggle')) continue;
        title.dataset.knitToggle = '';
        title.tabIndex = 0;
        title.setAttribute('role','button');
        title.addEventListener('click', event => {
          if (!event.target.closest('a')) expand(title, title.getAttribute('aria-expanded') !== 'true');
        });
        title.addEventListener('keydown', event => {
          if (event.target === title && ['Enter',' '].includes(event.key)) {
            event.preventDefault();
            title.click();
          }
        });
      }
      const latest = body === bodies[bodies.length - 1];
      for (const title of titles) expand(title, choices.get(title) ?? latest, false);
    }
  }

  function reveal(body, target) {
    const titles = sections(body);
    const previous = titles.filter(title => title.compareDocumentPosition(target) & Node.DOCUMENT_POSITION_FOLLOWING);
    if (previous.length) expand(previous.at(-1), true);
    target.scrollIntoView({block:'center', behavior:'smooth'});
    target.classList.add('knit-highlight');
    setTimeout(() => target.classList.remove('knit-highlight'), 4500);
  }

  document.addEventListener('click', event => {
    const link = event.target.closest('a[href^="#knit-cite-"]');
    const body = link?.closest(selector);
    if (!body) return;
    event.preventDefault();
    const number = Number(link.hash.slice('#knit-cite-'.length));
    let row = Array.from(body.querySelectorAll(':scope > h3')).at(-1)?.nextElementSibling;
    if (!Number.isSafeInteger(number) || number < 1) return;
    for (let i = 1; i < number && row; i++) row = row.nextElementSibling;
    if (row?.textContent.startsWith('[' + number + ']')) reveal(body, row);
  }, true);

  // The report sends literal excerpts. A range can cross emphasis and inline links.
  window.knitReveal = (step, quote) => {
    refresh();
    const body = step.querySelector(selector);
    if (!body) return false;
    const phrase = quote?.trim().replace(/\s+/g,' ');
    if (phrase) for (const block of body.children) {
      const match = block.textContent.replace(/\s/g,' ').indexOf(phrase);
      if (match < 0) continue;
      reveal(body, block);
      if (!window.CSS?.highlights || !window.Highlight) return true;
      const range = document.createRange();
      const walker = document.createTreeWalker(block, NodeFilter.SHOW_TEXT);
      let offset = 0;
      while (walker.nextNode()) {
        const node = walker.currentNode;
        if (offset <= match && match < offset + node.length) range.setStart(node, match-offset);
        if (offset + node.length >= match + phrase.length) {
          range.setEnd(node, match + phrase.length - offset);
          const mark = new Highlight(range);
          CSS.highlights.set('knit-quote', mark);
          setTimeout(() => {
            if (CSS.highlights.get('knit-quote') === mark) CSS.highlights.delete('knit-quote');
          }, 4500);
          break;
        }
        offset += node.length;
      }
      return true;
    }
    sections(body).forEach(title => expand(title, true));
    return false;
  };

  let frame;
  new MutationObserver(() => {
    if (!frame) frame = requestAnimationFrame(() => { frame = 0; refresh(); });
  }).observe(document.body, {subtree:true, childList:true});
  refresh();
})();
