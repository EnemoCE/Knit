(() => {
  const panel = document.createElement('aside');
  panel.id = "knit-panel";
  panel.hidden = true;
  panel.innerHTML = '<header><b>Отчёт</b><span role="status"></span><button id="knit-close" aria-label="Закрыть отчёт">✕</button></header><div class="knit-size" hidden></div><div class="knit-actions"><button id="knit-retry">Обновить отчёт ещё раз</button><button id="knit-stop" hidden>Остановить</button></div><p></p><iframe title="Отчёт Knit" hidden></iframe>';
  const frame = panel.querySelector("iframe");
  const picker = document.createElement("details");
  picker.className="knit-picker";
  picker.innerHTML='<summary>Отчёт этого чата · <b></b></summary><div><input type="search" aria-label="Поиск отчётов" placeholder="Поиск по названию"><div class="knit-results"></div><button data-bind="new">Новый отчёт</button><button data-bind="off">Не вести отчёт</button></div>';
  panel.querySelector("header").after(picker);
  const search = picker.querySelector("input");
  function listReports() {
    const term = search.value.toLocaleLowerCase().trim();
    const results = picker.querySelector(".knit-results");
    results.replaceChildren();
    for (const item of state.reports || []) {
      if (!item.title.toLocaleLowerCase().includes(term)) continue;
      const option = document.createElement("button");
      option.dataset.bind=item.id;
      option.textContent=item.title;
      if (item.id === state.report_id) {
        option.setAttribute("aria-current","true");
        option.disabled=true;
      }
      results.append(option);
    }
    if (!results.childElementCount) results.textContent = term ? "Ничего не найдено" : "Сохранённых отчётов пока нет";
  }
  search.oninput=listReports;
  picker.ontoggle=()=>{
    if (picker.open) {search.value="";listReports();search.focus()}
  };
  picker.onclick=e=>{
    const button=e.target.closest("button[data-bind]");
    if (button && !inFlight) sync("bind",{report_id:button.dataset.bind});
  };
  const field = document.createElement("label");
  field.className="knit-wishes";
  field.innerHTML='<span>Пожелания к этому отчёту</span><small role="status"></small><textarea rows="2" placeholder="Например, подробнее о методах"></textarea>';
  panel.querySelector(".knit-actions").before(field);
  const wishes=field.querySelector("textarea"), saved=field.querySelector("small");
  let dirty=false, timer, saving=Promise.resolve();
  function flush() {
    clearTimeout(timer);
    if(!dirty) return saving;
    const body=wishes.value, thread=currentThread, target=state.report_id;
    saving=saving.catch(()=>{}).then(async()=>{
      const r=await fetch("/knit/wishes?thread="+encodeURIComponent(thread)+"&report_id="+encodeURIComponent(target),{method:"POST",headers:{"X-Knit":"1"},body,keepalive:true,signal:AbortSignal.timeout(8000)});
      if(!r.ok) throw Error();
      if(body===wishes.value && thread===currentThread && target===state.report_id) {
        dirty=false;
        saved.textContent="Сохранено";
      }
    }).catch(()=>{ saved.textContent="Не сохранилось"; });
    return saving;
  }
  wishes.oninput=()=>{
    dirty=true;
    saved.textContent="Сохраняем…";
    clearTimeout(timer);
    timer=setTimeout(flush,350);
  };
  wishes.onblur=flush;
  window.addEventListener("pagehide",flush);
  const offer = document.createElement('section');
  offer.id = "knit-offer";
  offer.hidden = true;
  offer.innerHTML = '<b>Вести отчёт?</b><p>Редактор учтёт ответы этого чата. В панели можно выбрать и существующий отчёт. Вызовы модели оплачиваются отдельно.</p><button id="knit-begin">Вести отчёт</button><button id="knit-later">Не сейчас</button>';
  const style = document.createElement("style");
  style.textContent = `
    #delete-thread,#thread-history > .alert[role="status"].bg-blue-50 {display:none}
    #knit-report, #knit-panel button,#knit-offer button {font-size:14px;cursor:pointer;padding:7px 12px;border-radius:9px}
    #knit-report:hover,#knit-panel button:hover,#knit-offer button:hover {background:#8882}
    #knit-panel,#knit-offer {color:#232638;background:white;border:1px solid #dddfea;z-index:44}
    #knit-panel:not([hidden]) {display:flex;flex-direction:column;position:fixed;inset:0 0 0 auto;width:var(--knit-panel)}
    #knit-panel header {display:flex;align-items:center;padding:10px 16px;gap:12px;border-bottom:1px solid #dddfea}
    #knit-panel header span {font-size:13px;color:#6257c9;margin-right:auto}
    #knit-panel p {padding:12px 20px}
    .knit-picker {position:relative;padding:10px 16px 0;font-size:14px}
    .knit-picker summary {cursor:pointer;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
    .knit-picker summary b {color:#6257c9}
    .knit-picker summary:after {content:" ▾"}
    .knit-picker>div {position:absolute;inset:calc(100% + 6px) 12px auto;z-index:5;padding:10px;
      background:inherit;background-color:white;border:1px solid #d6d5e0;border-radius:12px;box-shadow:0 12px 32px #0001}
    .knit-picker input {display:block;width:100%;padding:8px;border:1px solid #d6d5e0;border-radius:8px;background:transparent}
    .knit-results {max-height:34vh;overflow:auto;display:grid;gap:4px;padding:8px 0;border-bottom:1px solid #8883}
    .knit-results button {text-align:left;overflow-wrap:anywhere}
    .knit-picker button[data-bind="new"] {color:#6257c9;font-weight:600}
    .dark .knit-picker>div {background-color:#252526}
    #knit-timing:not([hidden]) {display:flex;align-items:center;justify-content:space-between;
      gap:10px;padding:10px 16px 0;color:#565972;font-size:13px}
    #knit-timing time {font-variant-numeric:tabular-nums;color:#493eb3;font-weight:600}
    .knit-size {padding:10px 16px 0;font-size:13px;color:#565972}
    .knit-wishes:not([hidden]) {display:block;padding:12px 16px 0;font-size:13px;font-weight:550}
    .knit-wishes small {float:right;color:#6257c9;font-weight:400}
    .knit-wishes textarea {display:block;width:100%;margin-top:5px;border:1px solid #d6d5e0;
      border-radius:9px;padding:7px 10px;font-size:14px;font-weight:400;color:#232638;background:white;resize:vertical}
    .knit-actions:not([hidden]) {padding:10px 14px 0;display:flex;flex-wrap:wrap;gap:6px}
    #knit-panel .knit-actions button {color:#493eb3;background:#f3f1ff;font-size:13px}
    #knit-panel button:disabled {opacity:.55;cursor:default}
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
  const threadId = ()=>location.pathname.match(/^\/thread\/([^/]+)/)?.[1] || "";
  let currentThread = threadId();
  const button = document.createElement("button");
  button.id = "knit-report";
  button.textContent = "Отчёт";
  const retry = panel.querySelector("#knit-retry");
  const status = panel.querySelector("header span");
  const timing = document.createElement("div");
  timing.id = "knit-timing";
  timing.hidden = true;
  timing.innerHTML = '<span></span><time role="timer" aria-live="off"></time>';
  panel.querySelector(".knit-size").before(timing);
  const stage = timing.querySelector("span");
  const elapsed = timing.querySelector("time");
  let startedAt = null;
  function tick() {
    if (startedAt===null) return;
    const total = Math.max(0, Math.floor((performance.now()-startedAt)/1000));
    const pad = n => String(n).padStart(2,"0");
    const hours = Math.floor(total/3600);
    elapsed.textContent = (hours ? hours+":" : "") + pad(Math.floor(total/60)%60)+":"+pad(total%60);
  }
  setInterval(tick,1000);
  function showTiming(next) {
    const t=next.timing || {};
    const running=next.enabled && (next.state==="running" || next.rebuild?.active);
    const parts=[];
    startedAt=null;
    elapsed.textContent="";
    if (running) {
      parts.push(t.stage || "Готовим запрос");
      if (Number.isFinite(t.elapsed_ms)) startedAt=performance.now()-t.elapsed_ms;
    } else {
      if (t.stage) parts.push(t.stage);
      if (t.attempt) parts.push("Последняя попытка — "+t.attempt);
      if (t.saved) parts.push("Подготовка версии "+next.version+" — "+t.saved);
    }
    stage.textContent=parts.join(" · ");
    timing.hidden=!next.enabled || !parts.length;
    tick();
  }
  function connectionLost() {
    startedAt=null;
    status.textContent="Нет связи с сервером";
    button.textContent="Отчёт · нет связи";
    timing.hidden=true;
    offer.hidden=true;
    retry.disabled=true;
    panel.querySelector("#knit-stop").hidden=true;
    const hint=panel.querySelector("p");
    hint.hidden=false;
    hint.textContent="Проверяем связь с Knit. Состояние обновления пока неизвестно.";
  }
  let poll;
  function beginSync(post, thread) {
    // At most one GET per thread. A write invalidates any older read even
    // when an already-buffered response resolves after abort().
    if (inFlight || (!post && (document.hidden || poll?.thread===thread))) return;
    poll?.controller.abort();
    poll=null;
    if (post) {
      inFlight=true;
      return {current:()=>thread===threadId(), finish:()=>{inFlight=false}};
    }
    const controller=new AbortController();
    const timeout=setTimeout(()=>controller.abort(),8000);
    poll={controller,thread};
    return {
      signal:controller.signal,
      current:()=>poll?.controller===controller && thread===threadId(),
      finish:()=>{
        clearTimeout(timeout);
        if(poll?.controller===controller) poll=null;
      }
    };
  }
  function toggle(open) {
    panel.hidden = !open;
    document.body.classList.toggle("knit-open",open);
    button.setAttribute("aria-expanded",String(open));
    if(open && state.version && !frame.src) frame.src = "/report/"+state.book+"?panel=1";
  }
  const updateFindings = window.knitFindings(panel, data => {
    if (!inFlight) return sync("findings", data);
  });
  function apply(next) {
    if (state.report_id!==next.report_id) {
      frame.removeAttribute("src");
      picker.open=false;
      clearTimeout(timer);
      dirty=false;
      saved.textContent="";
    }
    state = next;
    showTiming(state);
    const selected = (state.reports || []).find(item=>item.id===state.report_id);
    picker.querySelector("b").textContent=selected?.title || (state.report_id?"Новый отчёт":"Не выбран");
    if (picker.open && document.activeElement!==search) listReports();
    field.hidden=!state.enabled;
    panel.querySelector(".knit-actions").hidden=!state.enabled;
    updateFindings(state);
    window.knitNav?.update(state, (action,data)=>{if(!inFlight) return sync(action,data)});
    button.textContent = state.enabled ? "Отчёт" : "Вести отчёт";
    offer.hidden = state.enabled || (!manual && !state.suggest) || muted;
    if (!state.enabled) {
      frame.hidden=true;
      status.textContent="";
      panel.querySelector(".knit-size").hidden=true;
      const hint = panel.querySelector("p");
      hint.hidden=false;
      hint.textContent = threadId() ? "Выберите отчёт выше или начните новый." : "Отправьте первое сообщение, чтобы выбрать отчёт.";
      return;
    }
    const size = panel.querySelector(".knit-size");
    size.textContent = state.size || "";
    size.hidden = !state.size;
    if(!dirty && document.activeElement!==wishes) wishes.value=state.wishes || "";
    const busy = state.rebuild.active || state.state==="running";
    const failed = !busy && (state.rebuild.error || state.skipped>0);
    retry.disabled = busy || !state.rebuild.available;
    panel.querySelector("#knit-stop").hidden = !state.rebuild.active;
    status.textContent = busy ? "Отчёт обновляется…" : failed ? "Обновление не завершено" :
      state.version ? "Версия "+state.version : "Ждём обновления";
    const hint = panel.querySelector("p");
    hint.hidden = !!state.version && !failed;
    hint.textContent = failed ? state.rebuild.error || "Не все ответы учтены. Нажмите «Обновить отчёт ещё раз»." :
      busy ? "Модель готовит первую версию. Можно продолжать чат." :
      "Первая версия появится после содержательного ответа.";
    frame.hidden = !state.version;
    if (!panel.hidden) toggle(true);
  }
  async function sync(action="status", data) {
    const post = action!=="status";
    const thread = threadId();
    const request = beginSync(post, thread);
    if (!request) return;
    try {
      if (currentThread !== thread) {
        if(dirty) await flush();
        currentThread=thread;
        manual=muted=false;
      }
      if(action==="repeat" || action==="bind") await flush();
      if (!request.current()) return;
      const target = post && state.report_id ? "&report_id="+encodeURIComponent(state.report_id) : "";
      const send = async (name,payload)=>fetch("/knit/"+name+"?thread="+encodeURIComponent(thread)+target,{
        method: post?"POST":"GET",signal:post ? AbortSignal.timeout(12000) : request.signal,cache:"no-store",headers:{"X-Knit":"1"},
        body:name==="repeat" ? wishes.value : JSON.stringify(payload)});
      let response = await send(action,data);
      while (true) {
        if (!request.current()) return;
        if(response.status===409) { window.alert((await response.json()).detail); return; }
        if(!response.ok) throw Error();
        const next = await response.json();
        if (!request.current()) return;
        if(next.count) {
          if(!window.confirm("В отчёт войдут ответы из истории этого чата. Количество — "+next.count+
              ". Редактор выполнит одно платное обновление. Продолжить?")) return;
          const report_id = data?.report_id || state.report_id;
          response=await send("bind",{report_id,confirmed:next.count});
          continue;
        }
        apply(next);
        if(action==="start" || action==="bind") {picker.open=false;toggle(true)}
        break;
      }
    } catch {
      if (!request.current()) return;
      connectionLost();
      if(post) panel.querySelector("p").textContent =
        "Ответ сервера не получен. Проверяем состояние. Повторно запрос не отправляем.";
    } finally {request.finish()}
  }
  button.onclick = ()=> {
    toggle(panel.hidden);
    if(!panel.hidden && !state.enabled) picker.open=true;
  };
  panel.querySelector("#knit-close").onclick = ()=>toggle(false);
  retry.onclick=()=>{if(!inFlight)sync("repeat")};
  panel.querySelector("#knit-stop").onclick=()=>{if(!inFlight)sync("stop")};
  offer.querySelector("#knit-begin").onclick = ()=>{if(!inFlight)sync("start")};
  offer.querySelector("#knit-later").onclick = ()=>{manual=false;muted=true;offer.hidden=true;sync("dismiss")};
  const spending = document.createElement('button');
  spending.id = "knit-spending";
  spending.textContent = "Расходы";
  spending.setAttribute("aria-haspopup","dialog");
  const card = document.createElement("dialog");
  card.id = "knit-costs";
  card.setAttribute("aria-labelledby","knit-costs-title");
  card.innerHTML = '<header><h2 id="knit-costs-title">Расходы</h2><button type="button">Закрыть</button></header><div></div>';
  card.querySelector("button").onclick = ()=>card.close();
  card.onclick = e=>{
    if(e.target!==card) return;
    const r=card.getBoundingClientRect();
    if(e.clientX<r.left || e.clientX>r.right || e.clientY<r.top || e.clientY>r.bottom)card.close();
  };
  document.body.append(card);
  spending.onclick = async()=>{
    const body = card.querySelector("div");
    body.textContent = "Загружаем…";
    card.showModal();
    try {
      const thread = threadId();
      const r = await fetch("/knit/spending?thread="+encodeURIComponent(thread),{cache:"no-store"});
      if(!r.ok)throw Error();
      body.innerHTML = await r.text();
    } catch {body.textContent="Не удалось загрузить расходы. Откройте карточку ещё раз."}
  };
  style.textContent += `
    #knit-spending {font-size:14px;padding:7px 10px;border-radius:9px;cursor:pointer}
    #knit-spending:hover {background:#8882}
    #knit-costs {position:fixed;inset:0;margin:auto;padding:20px 24px 24px;max-height:85dvh;
      overflow:auto;width:min(410px,94vw);background:#fff;color:#242433;
      border-radius:18px;border:1px solid #8884;box-shadow:0 12px 50px #0002;font-size:15px}
    .dark #knit-costs,.dark #knit-offer {background:#252526;color:#fafafa}
    #chat-settings [role="tabpanel"] {gap:12px}
    #chat-settings [role="tabpanel"] input {height:34px}
    #chat-settings [role="tabpanel"] [role="combobox"] {min-height:34px;height:auto}
    #knit-costs::backdrop {background:#12132252}
    #knit-costs header {display:flex;justify-content:space-between;align-items:center;margin-bottom:12px}
    #knit-costs h2 {font-size:20px;font-weight:650;letter-spacing:-.4px}
    #knit-costs button {padding:6px 10px;color:inherit;font-size:14px;background:#8882;cursor:pointer;border-radius:8px}
    #knit-costs .cost-line {display:grid;grid-template-columns:1fr auto 12px;gap:8px;align-items:center;
       padding:11px 0;font-weight:500;line-height:1.35}
    #knit-costs .cost-line span {font-variant-numeric:tabular-nums;white-space:nowrap;text-align:right}
    #knit-costs summary {cursor:pointer;list-style:none}
    #knit-costs summary::-webkit-details-marker {display:none}
    #knit-costs summary:after {content:"▸";opacity:.65}
    #knit-costs details[open] > summary:after {content:"▾"}
    #knit-costs > div > details {border-bottom:1px solid #8883}
    #knit-costs details[open] {padding-bottom:6px}
    #knit-costs details > :not(summary) {margin-left:14px}
    #knit-costs details > :not(summary) .cost-line,#knit-costs details > div.cost-line {padding:6px 0;font-weight:400;font-size:14px;opacity:.85}
    #knit-costs p {font-size:13px;line-height:1.5;margin:6px 0 0;opacity:.73}
    @media(max-width:540px){#knit-spending,#knit-report {font-size:12px;padding:6px 4px}}
  `;
  let focus;
  function highlight({step, quote, before, url, index, role, whole}) {
    let el = document.getElementById(step) || document.getElementById("step-"+step);
    if (!el && Number.isInteger(index) && new URL(url,location.href).pathname===location.pathname) {
      // Chainlit assigns transient IDs until the current chat is reloaded.
      const candidate = document.querySelectorAll('[data-step-type="user_message"],[data-step-type="assistant_message"]')[index];
      if (candidate?.dataset.stepType===role+"_message") el=candidate;
    }
    if (!el) return false;
    if (quote) return !!window.knitReveal?.(el,quote,before,whole);
    el.scrollIntoView({block:"center",behavior:"smooth"});
    el.classList.add("knit-highlight");
    setTimeout(()=>el.classList.remove("knit-highlight"),4500);
    return true;
  }
  async function followHash() {
    focus = null;
    const hash = location.hash;
    if (!hash.startsWith("#knit-")) return;
    const [step, anchor] = hash.slice(6).split("~");
    if (!anchor) focus={step};
    else {
      if (!/^s\d+\.\d+:\d+:\d+$/.test(anchor)) return;
      try {
        const response = await fetch("/knit/source?anchor="+encodeURIComponent(anchor),{cache:"no-store"});
        if (!response.ok) return;
        const data = await response.json();
        if (location.hash!==hash || data.step!==step) return;
        focus=data;
      } catch { return; }
    }
    renderHeader();
  }
  window.addEventListener("hashchange", followHash);
  window.addEventListener("message",e=>{
    if(e.origin===location.origin && e.source===frame.contentWindow && e.data?.step) {
      if(!highlight(e.data)) frame.contentWindow.postMessage({showExcerpt:true},location.origin);
      else if (window.innerWidth<1000) toggle(false);
    }
  });
  function renderHeader() {
    const logo=document.querySelector("#welcome-screen img.logo");
    if (logo && logo.alt!=="Knit") logo.alt="Knit";
    const toolbar=document.querySelector("#readme-button")?.parentElement;
    if(toolbar && !button.isConnected)toolbar.prepend(spending,button);
    if(focus && highlight(focus)) focus=null;
  }
  new MutationObserver(renderHeader).observe(document.body,{childList:true,subtree:true});
  followHash();
  renderHeader();
  sync();
  document.addEventListener("visibilitychange",()=>{ if(!document.hidden) sync(); });
  setInterval(()=>sync(),3000);
})();

// Let a reader open the private, server-rendered transcript if the socket stalls.
(() => {
  const link = document.createElement('a');
  link.id = 'knit-saved-chat';
  link.textContent = 'Чат загружается · Открыть сохранённые ответы';
  link.style.cssText = 'position:fixed;bottom:16%;left:50%;transform:translateX(-50%);z-index:101;background:#554bd8;color:white;border-radius:14px;padding:12px 18px;text-align:center';
  let last, since;
  setInterval(() => {
    const thread = location.pathname.match(/^\/thread\/([^/]+)$/)?.[1];
    if (thread !== last || !thread || document.querySelector('[data-step-type="user_message"],#chat-input')) {
      last = thread;
      since = performance.now();
      link.remove();
    } else if (performance.now() - since >= 6000 && !link.isConnected) {
      link.href = '/knit/saved/' + thread;
      document.body.append(link);
    }
  }, 1000);
})();
