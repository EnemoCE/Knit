(() => {
  const panel = document.createElement('aside');
  panel.id = "knit-panel";
  panel.hidden = true;
  panel.innerHTML = '<header><b>Отчёт</b><span role="status"></span><button id="knit-retry" hidden>Повторить</button><button id="knit-close" aria-label="Закрыть отчёт">✕</button></header><p></p><iframe title="Отчёт Knit" hidden></iframe>';
  const frame = panel.querySelector("iframe");
  const offer = document.createElement('section');
  offer.id = "knit-offer";
  offer.hidden = true;
  offer.innerHTML = '<b>Вести отчёт?</b><p>Редактор обработает завершённые обмены всех чатов этой тетради и будет добавлять новые. Вызовы модели оплачиваются отдельно.</p><button id="knit-begin">Вести отчёт</button><button id="knit-later">Не сейчас</button>';
  const style = document.createElement("style");
  style.textContent = `
    #delete-thread,#thread-history > .alert[role="status"].bg-blue-50 {display:none}
    #knit-report, #knit-panel button,#knit-offer button {font-size:14px;cursor:pointer;padding:7px 12px;border-radius:9px}
    #knit-report:hover,#knit-panel button:hover,#knit-offer button:hover {background:#8882}
    #knit-panel,#knit-offer {color:#232638;background:white;border:1px solid #dddfea;z-index:44}
    #knit-panel:not([hidden]) {display:flex;flex-direction:column;position:fixed;inset:0 0 0 auto;width:var(--knit-panel)}
    #knit-panel header {display:flex;align-items:center;padding:10px 16px;gap:12px;border-bottom:1px solid #dddfea}
    #knit-panel header span {font-size:13px;color:#6257c9;margin-right:auto}
    #knit-panel p {padding:24px}
    #knit-panel iframe {width:100%;flex:1;border:0}
    #knit-offer {position:fixed;bottom:110px;right:24px;width:min(380px,90vw);border-radius:16px;box-shadow:0 10px 64px #0002;padding:20px}
    #knit-offer p {margin:8px 0 14px;font-size:14px;line-height:1.55}
    #knit-offer #knit-begin {background:#554bd8;color:white;margin-right:8px}
    body {--knit-panel:clamp(410px,40vw,760px)}
    @media(min-width:1000px){body.knit-open{padding-right:var(--knit-panel)}}
    @media(max-width:999px){body{--knit-panel:min(100vw,560px)}}
    .knit-highlight {outline:3px solid #8e85fe;outline-offset:3px;border-radius:8px}
  `;
  document.head.append(style);
  document.body.append(panel, offer);
  let state = {}, manual = false, muted = false, inFlight = false;
  const button = document.createElement("button");
  button.id = "knit-report";
  button.textContent = "Отчёт";
  const retry = panel.querySelector("#knit-retry");
  const status = panel.querySelector("span");
  function toggle(open) {
    panel.hidden = !open;
    document.body.classList.toggle("knit-open",open);
    button.setAttribute("aria-expanded",String(open));
    if(open && state.version && !frame.src) frame.src = "/report/"+state.book+"?panel=1";
  }
  function apply(next) {
    state = next;
    button.textContent = state.enabled ? "Отчёт" : "Вести отчёт";
    offer.hidden = state.enabled || (!manual && !state.suggest) || muted;
    if (!state.enabled) return;
    const failed = !["idle","running","ok","unchanged"].includes(state.state);
    retry.hidden = !failed;
    status.textContent = failed ? "Сбой редактора" : state.state==="running" ? "Обновляется…" :
      state.version ? "Версия "+state.version : "Ждём обновления";
    const hint = panel.querySelector("p");
    hint.hidden = !!state.version;
    hint.textContent = failed ? "Не удалось обновить отчёт. Проверьте модель и повторите." :
      state.state==="running" ? "Модель готовит первую версию. Можно продолжать чат." :
      "Первая версия появится после содержательного обмена.";
    frame.hidden = !state.version;
    if (!panel.hidden) toggle(true);
  }
  async function sync(action="status") {
    const post = action!=="status";
    if (!post && (inFlight || document.hidden)) return;
    if (post) inFlight = true;
    try {
      const r = await fetch("/knit/"+action, {method: post?"POST":"GET",cache:"no-store",headers:{"X-Knit":"1"}});
      if(!r.ok) throw Error();
      const next = await r.json();
      if(post || !inFlight) apply(next);
      if(action==="start") toggle(true);
    } catch {
      if(post) window.alert("Не удалось связаться с Knit. Обновите страницу и повторите.");
    } finally {if(post) inFlight=false}
  }
  button.onclick = ()=> {
    if(state.enabled) toggle(panel.hidden);
    else {muted = false;manual = !offer.hidden ? false : true;offer.hidden = !manual}
  };
  panel.querySelector("#knit-close").onclick = ()=>toggle(false);
  retry.onclick=()=>sync("retry");
  offer.querySelector("#knit-begin").onclick = ()=>{if(!inFlight)sync("start")};
  offer.querySelector("#knit-later").onclick = ()=>{manual=false;muted=true;offer.hidden=true;sync("dismiss")};
  let focus = location.hash.startsWith("#knit-") ? location.hash.slice(6) : "";
  function highlight(id) {
    const el = document.getElementById(id) || document.getElementById("step-"+id);
    if (!el) return false;
    el.scrollIntoView({block:"center",behavior:"smooth"});
    el.classList.add("knit-highlight");
    setTimeout(()=>el.classList.remove("knit-highlight"),4500);
    return true;
  }
  window.addEventListener("message",e=>{
    if(e.origin===location.origin && e.source===frame.contentWindow && e.data?.step)highlight(e.data.step);
  });
  function renderHeader() {
    const logo=document.querySelector("#welcome-screen img.logo");
    if (logo && logo.alt!=="Knit") logo.alt="Knit";
    const toolbar=document.querySelector("#readme-button")?.parentElement;
    if(toolbar && !button.isConnected)toolbar.prepend(button);
    if(focus && highlight(focus)) focus="";
  }
  new MutationObserver(renderHeader).observe(document.body,{childList:true,subtree:true});
  renderHeader();
  sync();
  setInterval(()=>sync(),3000);
})();
