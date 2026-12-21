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

  // Match source Markdown to rendered text without wrapping or replacing React nodes.
  // Keep the text-node position of each UTF-16 unit, including across inline markup.
  function visibleWords(source) {
    return source.replace(/\[d\d+\]/g, "")
      .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
      .replace(/^\s*(?:#{1,6}|>|[-+*]|\d+[.)])\s+/gm, "")
      .replace(/[\s*_`~]/g, "");
  }

  function locate(body, quote, before) {
    const phrase = visibleWords(quote);
    if (!phrase) return;
    const map = [], walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
    let text = "";
    while (walker.nextNode()) {
      const node = walker.currentNode;
      if (node.parentElement.closest('button,script,style,a[href^="#knit-cite-"]')) continue;
      for (let i=0; i<node.length; i++) {
        const char = node.data[i];
        if (/[\s*_`~]/.test(char)) continue;
        map.push([node,i]);
        text += char;
      }
    }
    let at = text.indexOf(phrase);
    if (at<0) return;
    // Markdown can make two different source passages look identical.
    if (text.indexOf(phrase, at+1)>=0) {
      const prefix = visibleWords(before);
      at = text.indexOf(prefix+phrase);
      if (at<0) return;
      at += prefix.length;
    }
    const range = document.createRange();
    range.setStart(...map[at]);
    const [last,offset] = map[at+phrase.length-1];
    range.setEnd(last,offset+1);
    return range;
  }

  function scrollToRange(range, body) {
    // Centre the quoted line itself, even in a paragraph taller than the viewport.
    const rect = range.getClientRects()[0];
    if (!rect) return;
    for (let el=body; el; el=el.parentElement) {
      if (el.scrollHeight>el.clientHeight && /^(auto|scroll)$/.test(getComputedStyle(el).overflowY)) {
        el.scrollBy({top:rect.top-el.getBoundingClientRect().top+(rect.height-el.clientHeight)/2});
        return;
      }
    }
    window.scrollBy({top:rect.top+(rect.height-innerHeight)/2});
  }

  window.knitReveal = (step, quote, before="", whole=false) => {
    refresh();
    const body = step.querySelector(".message-content .prose") ||
      step.querySelector(".message-content") || step.querySelector(".prose");
    if (!body) return false;
    let range = locate(body, quote, before);
    if (!range && whole && body.textContent.trim()) {
      range = document.createRange();
      range.selectNodeContents(body);
    }
    if (!range) return false;
    const titles = sections(body);
    for (const title of titles) {
      for (let part=title.nextElementSibling; part && !part.hasAttribute("data-knit-toggle");
           part=part.nextElementSibling) {
        if (range.intersectsNode(part)) { expand(title,true); break; }
      }
    }
    scrollToRange(range,body);
    if (window.CSS?.highlights && window.Highlight) {
      const mark = new Highlight(range);
      CSS.highlights.set("knit-quote", mark);
      setTimeout(() => {
        if (CSS.highlights.get("knit-quote")===mark) CSS.highlights.delete("knit-quote");
      }, 8000);
    } else {
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
    }
    return true;
  };

  let frame;
  new MutationObserver(() => {
    if (!frame) frame = requestAnimationFrame(() => { frame = 0; refresh(); });
  }).observe(document.body, {subtree:true, childList:true});
  refresh();
})();
