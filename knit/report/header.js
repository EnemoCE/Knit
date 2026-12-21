(() => {
  const panel = document.createElement('aside');
  panel.id = "knit-panel";
  panel.hidden = true;
  panel.innerHTML = '<header><b>Отчёт</b><span role="status"></span><button id="knit-retry" hidden>Повторить</button><button id="knit-close" aria-label="Закрыть отчёт">✕</button></header><p></p><iframe title="Отчёт Knit" hidden></iframe>';
  const frame = panel.querySelector("iframe");
  const actions = document.createElement("div");
  actions.className = "knit-actions";
  actions.innerHTML = '<button data-job="regenerate">Сгенерировать заново</button><button data-job="restructure">Привести в порядок</button><button data-job="stop" hidden>Остановить</button><small role="alert"></small>';
  panel.querySelector("header").after(actions);
  const [regenerate, restructure, stop] = actions.querySelectorAll("button");
  const warning = actions.querySelector("small");
  const confirmJob = document.createElement("dialog");
  confirmJob.id = "knit-confirm";
  confirmJob.innerHTML = '<form method="dialog"><strong></strong><p></p><button value="cancel" autofocus>Отмена</button> <button value="run">Начать</button></form>';
  panel.append(confirmJob);
  const offer = document.createElement('section');
  offer.id = "knit-offer";
  offer.hidden = true;
  offer.innerHTML = '<b>Вести отчёт?</b><p>Редактор обработает вопросы и ответы из всех чатов этой тетради и будет добавлять новые. Вызовы модели оплачиваются отдельно.</p><button id="knit-begin">Вести отчёт</button><button id="knit-later">Не сейчас</button>';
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
    .knit-actions:not([hidden]) {display:flex;flex-wrap:wrap;gap:6px;padding:10px 14px}
    #knit-panel .knit-actions button {color:#493eb3;background:#f3f1ff;font-size:13px}
    #knit-panel button:disabled {opacity:.55;cursor:default}
    .knit-actions small {width:100%;color:#932f2f}
    .knit-actions small:empty {display:none}
    #knit-confirm {margin:auto;padding:22px;border-radius:16px;width:min(410px,94vw);background:white;color:#232638}
    #knit-confirm::backdrop {background:#15163666}
    #knit-panel #knit-confirm p {white-space:pre-line;margin:12px 0 18px;font-size:15px;padding:0}
    #knit-panel #knit-confirm button[value=run] {background:#554bd8;color:white}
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
    const job=state.rebuild;
    actions.hidden=!state.version && !job.total;
    regenerate.disabled=job.active || state.state==="running" || !job.total;
    restructure.disabled=job.active || state.state==="running" || !state.version;
    stop.hidden=!job.active;
    warning.textContent=job.error || "";
    const failed = state.state!=="running" && state.skipped>0;
    retry.hidden = !failed || job.active;
    status.textContent = failed ? "Не все ответы учтены" : state.state==="running" ? "Обновляется…" :
      state.version ? "Версия "+state.version : "Ждём обновления";
    if(job.active) status.textContent=job.mode==="restructure" ? "Перестраиваем…" :
      "Обработано "+job.done+" из "+job.total+" ответов";
    const hint = panel.querySelector("p");
    hint.hidden = !!state.version && !failed;
    hint.textContent = failed ? "Ответов вне отчёта: "+state.skipped+". Нажмите «Повторить», чтобы продолжить с сохранённых правок. При ошибке модели верните модель по умолчанию в настройках." :
      state.state==="running" ? "Модель готовит первую версию. Можно продолжать чат." :
      "Первая версия появится после содержательного ответа.";
    frame.hidden = !state.version;
    if (!panel.hidden) toggle(true);
  }
  async function sync(action="status") {
    const post = action!=="status";
    if (!post && (inFlight || document.hidden)) return;
    if (post) inFlight = true;
    try {
      const thread = threadId();
      if (currentThread !== thread) {
        currentThread=thread;
        manual=muted=false;
      }
      const r = await fetch("/knit/"+action+"?thread="+encodeURIComponent(thread), {method: post?"POST":"GET",cache:"no-store",headers:{"X-Knit":"1"}});
      if(r.status===409) {
        window.alert((await r.json()).detail);
        return;
      }
      if(!r.ok) throw Error();
      const next = await r.json();
      if(thread===threadId() && (post || !inFlight)) apply(next);
      if(action==="start") toggle(true);
    } catch {
      if(post) window.alert("Не удалось связаться с Knit. Обновите страницу и повторите.");
    } finally {if(post) inFlight=false}
  }
  button.onclick = ()=> {
    if(state.enabled) toggle(panel.hidden);
    else {muted = false;manual = offer.hidden; muted = !manual; offer.hidden = !manual}
  };
  panel.querySelector("#knit-close").onclick = ()=>toggle(false);
  retry.onclick=()=>sync("retry");
  for(const action of [regenerate,restructure]) action.onclick=()=>{
    const job=state.rebuild;
    confirmJob.dataset.job=action.dataset.job;
    confirmJob.returnValue="cancel";
    confirmJob.querySelector("strong").textContent=action.textContent+"?";
    const price=job.estimate==null ? "Для оценки цены пока мало данных." :
      "По прошлым запускам это примерно "+number.format(job.estimate)+" ₽. Итоговая цена может отличаться.";
    confirmJob.querySelector("p").textContent=(action===regenerate ?
      "Редактор заново прочитает все чаты этой тетради. Ответов для обработки — "+job.total+". "+price :
      "Редактор перестроит последнюю версию отчёта, сохранив содержание и ссылки. Переписку он перечитывать не будет. Вызов модели платный.")+
      "\n\nРезультат сохранится как новая версия. Предыдущие останутся доступны.";
    confirmJob.showModal();
  };
  confirmJob.onclose=()=>{
    if(confirmJob.returnValue==="run" && !inFlight) sync(confirmJob.dataset.job);
  };
  stop.onclick=()=>{if(!inFlight)sync("stop")};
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
  const number = new Intl.NumberFormat("ru-RU",{minimumFractionDigits:2, maximumFractionDigits:2});
  const money = n=>number.format(n)+" ₽";
  function expense(parent,label,cost,details) {
    if(cost==null || (cost<=0 && !["Потрачено всего","На счёте осталось"].includes(label)))return;
    const group = document.createElement(details?"details":"div");
    const line = document.createElement(details?"summary":"div");
    const value = document.createElement("span");
    value.textContent=money(cost);
    line.className="cost-line";
    line.append(label,value);
    group.append(line);
    if(details)details(group);
    parent.append(group);
  }
  spending.onclick = async()=>{
    const body = card.querySelector("div");
    body.textContent = "Загружаем…";
    card.showModal();
    try {
      const thread = threadId();
      const r = await fetch("/knit/spending?thread="+encodeURIComponent(thread),{cache:"no-store"});
      if(!r.ok)throw Error();
      const d = await r.json();
      body.replaceChildren();
      expense(body,"Потрачено всего",d.total,d.total>0 && (group=>{
        expense(group,"разговоры",d.conversations);
        expense(group,"отчёты",d.reports);
        expense(group,"проверки качества",d.tests,tests=>{
          for(const [name,value] of Object.entries(d.stages))expense(tests,name,value);
        });
      }));
      expense(body,"Этот чат",d.chat.chat,group=>{
        expense(group,"ответы",d.chat.assistant);
        expense(group,"отчёт",d.chat.editor);
        expense(group,"название",d.chat.title);
      });
      expense(body,"На счёте осталось",d.balance);
      function note(text) {
        const p=document.createElement("p");
        p.textContent=text;
        body.append(p);
      }
      if(d.extra>0)note("возможно, списано ещё до "+money(Math.ceil(d.extra*100)/100));
      if(d.limit) note("использовано "+Math.floor(d.total/d.limit*100)+" % предела в "+d.limit.toLocaleString("ru-RU")+" ₽");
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
    #knit-costs details > :not(summary) .cost-line {padding:6px 0;font-weight:400;font-size:14px;opacity:.85}
    #knit-costs p {font-size:13px;line-height:1.5;margin:6px 0 0;opacity:.73}
    @media(max-width:540px){#knit-spending,#knit-report {font-size:12px;padding:6px 4px}}
  `;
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
    if(e.origin===location.origin && e.source===frame.contentWindow && e.data?.step) {
      if(!highlight(e.data.step)) frame.contentWindow.postMessage({showExcerpt:true},location.origin);
    }
  });
  function renderHeader() {
    const logo=document.querySelector("#welcome-screen img.logo");
    if (logo && logo.alt!=="Knit") logo.alt="Knit";
    const toolbar=document.querySelector("#readme-button")?.parentElement;
    if(toolbar && !button.isConnected)toolbar.prepend(spending,button);
    if(focus && highlight(focus)) focus="";
  }
  new MutationObserver(renderHeader).observe(document.body,{childList:true,subtree:true});
  renderHeader();
  sync();
  setInterval(()=>sync(),3000);
})();
