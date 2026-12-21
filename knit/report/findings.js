// SPDX-License-Identifier: AGPL-3.0-only
window.knitFindings = (panel, decide) => {
  const button = document.createElement("button");
  button.hidden = true;
  button.setAttribute("aria-controls", "knit-findings");
  panel.querySelector(".knit-actions").append(button);
  const card = document.createElement("section");
  card.id = "knit-findings";
  card.hidden = true;
  card.setAttribute("aria-labelledby", "knit-findings-title");
  card.innerHTML = `
    <header><b id="knit-findings-title">Новые наблюдения и выводы</b>
      <button aria-label="Закрыть" data-hide>✕</button></header>
    <div></div>
    <p>В память тетради попадут только отмеченные выводы. Остальные больше не предложим.</p>
    <footer><button data-save>Сохранить выбранные</button>
      <button data-reject>Отклонить все</button><button data-hide>Скрыть</button></footer>`;
  const style = document.createElement("style");
  style.textContent = `
    #knit-findings {position:fixed;z-index:46;bottom:min(110px,16dvh);right:min(20px,4vw);
      width:min(440px,92vw);max-height:64dvh;overflow:auto;overflow-wrap:anywhere;
      padding:16px;border:1px solid #8884;border-radius:16px;background:white;color:#232638;
      box-shadow:0 10px 60px #0002;font-size:14px;line-height:1.45}
    @media(min-width:1000px){body.knit-open #knit-findings{right:calc(var(--knit-panel) + 18px)}}
    .dark #knit-findings {background:#252526;color:#fafafa}
    #knit-findings header,#knit-findings footer {display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap}
    #knit-findings label {display:flex;gap:10px;padding:9px 0;align-items:baseline;cursor:pointer}
    #knit-findings input {accent-color:#554bd8;flex:none}
    #knit-findings p {opacity:.78;font-size:13px;margin:6px 0 12px}
    #knit-findings button {cursor:pointer;padding:7px 10px;border-radius:9px}
    #knit-findings button:hover {background:#8882}
    #knit-findings [data-save] {background:#554bd8;color:white}
    #knit-findings button:disabled {opacity:.55;cursor:default}
  `;
  document.head.append(style);
  document.body.append(card);
  const list = card.querySelector("div");
  const save = card.querySelector("[data-save]");
  const reject = card.querySelector("[data-reject]");
  const checked = () => Array.from(list.querySelectorAll("input:checked"), el => Number(el.value));
  let shown = [], version, book, busy = false;
  button.onclick = () => {
    card.hidden = false;
    list.querySelector("input")?.focus();
  };
  card.querySelectorAll("[data-hide]").forEach(el => {
    el.onclick = () => { card.hidden = true; };
  });
  function refresh() {
    save.disabled = busy || !checked().length;
    reject.disabled = busy || !!checked().length;
  }
  list.onchange = refresh;
  save.onclick = reject.onclick = async () => {
    busy = true;
    refresh();
    try {
      await decide({version, shown, selected: checked()});
    } finally { busy = false; refresh(); }
  };
  return state => {
    const rows = state.enabled ? state.findings || [] : [];
    version = state.version;
    if (book === state.book && shown.length === rows.length && rows.every((r,i) => shown[i]===r.id)) return;
    const keep = book === state.book ? checked() : [];
    const fresh = book !== state.book || rows.some(r => !shown.includes(r.id));
    book = state.book;
    shown = rows.map(r => r.id);
    button.hidden = !rows.length;
    button.textContent = "Ждут решения: " + rows.length;
    list.replaceChildren();
    for (const item of rows) {
      const row = document.createElement("label");
      const check = document.createElement("input");
      check.type = "checkbox";
      check.value = item.id;
      check.checked = keep.includes(item.id);
      row.append(check, document.createTextNode(item.text));
      list.append(row);
    }
    refresh();
    card.hidden = !rows.length || (!fresh && card.hidden);
  };
};
