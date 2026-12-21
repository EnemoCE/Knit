// SPDX-License-Identifier: AGPL-3.0-only
// Keep one sidebar component across React's desktop/mobile sidebar remounts.
(() => {
  const panel = document.createElement("nav");
  panel.id = "knit-nav";
  panel.setAttribute("aria-label", "Тетрадь");
  panel.innerHTML = `
    <details id="knit-reports"><summary>Отчёты <span></span></summary>
      <input type="search" aria-label="Поиск по названию отчёта" placeholder="Поиск по названию">
      <div></div></details>
    <details id="knit-notes"><summary>Выводы и наблюдения <span></span></summary>
      <select aria-label="Выбрать отчёты"><option value="all">Все отчёты</option>
        <option value="current">Отчёт этого чата</option></select>
      <select aria-label="Вид записи"><option value="">Все виды записей</option>
        <option value="finding">Выводы</option><option value="observation">Наблюдения</option>
        <option value="idea">Идеи</option></select><div></div></details>
    <details id="knit-decisions"><summary>Решения <span></span></summary><div></div></details>
    <p role="status" hidden></p>`;
  const style = document.createElement("style");
  style.textContent = `
    #knit-nav {box-sizing:border-box;flex:none;min-width:0;width:100%;max-height:min(56dvh,570px);
      overflow:auto;overscroll-behavior:contain;padding:7px 10px 12px;border-top:1px solid #8883;
      font-size:13px;line-height:1.45;overflow-wrap:anywhere}
    #knit-nav summary {display:flex;align-items:center;gap:6px;cursor:pointer;padding:7px 3px;list-style:none}
    #knit-nav summary::-webkit-details-marker {display:none}
    #knit-nav summary:before {content:"›";font-size:17px;line-height:1;opacity:.65}
    #knit-nav details[open]>summary:before {transform:rotate(90deg)}
    #knit-nav>details>summary {font-weight:550}
    #knit-nav summary span {margin-left:auto;font-size:12px;opacity:.72;font-variant-numeric:tabular-nums}
    #knit-nav input[type=search],#knit-nav select {display:block;width:100%;max-width:100%;
      background:transparent;color:inherit;padding:5px 7px;border-radius:8px;
      border:1px solid #8884;margin:4px 0;font:inherit}
    #knit-nav article,#knit-nav .knit-entry {padding:8px;border-top:1px solid #8882}
    #knit-nav .knit-entry[aria-current] {background:#8975ff1c;border-radius:8px}
    #knit-nav .knit-entry summary {padding:0 0 3px;font-weight:550}
    #knit-nav small {display:block;font-size:12px;font-weight:400;opacity:.72;line-height:1.45;margin:3px 0}
    #knit-nav a,#knit-nav button {display:inline-block;font:inherit;color:inherit;text-decoration:underline;
      text-underline-offset:3px;text-decoration-color:#8888;cursor:pointer;padding:4px 8px 4px 0;text-align:left}
    #knit-nav :is(a,button,summary):hover {text-decoration:underline}
    #knit-nav button:disabled {opacity:.5;cursor:default}
    #knit-nav label {display:flex;align-items:baseline;gap:6px;margin:6px 0;cursor:pointer}
    #knit-nav input[type=checkbox] {flex:none;accent-color:#6855d3}
    #knit-nav p[role=status] {padding:7px 3px;color:#c5533a}
    #knit-nav .knit-queue>summary {color:light-dark(#5140a5,#c5bcff)}
    [data-collapsible=icon] #knit-nav {display:none}
  `;
  document.head.append(style);
  const reports = panel.querySelector("#knit-reports>div");
  const notes = panel.querySelector("#knit-notes>div");
  const decisions = panel.querySelector("#knit-decisions>div");
  const search = panel.querySelector("input");
  const [scope,kind] = panel.querySelectorAll("select");
  const notice = panel.querySelector("[role=status]");
  const thread = () => location.pathname.match(/^\/thread\/([^/]+)/)?.[1] || "";
  const endpoint = action => "/knit/"+action+"?thread="+encodeURIComponent(thread());
  let data, signature, sync, reading, busy=false, previous="", lastRead=0, shownThread;

  function el(parent, tag, text) {
    const node = document.createElement(tag);
    if (text!==undefined) node.textContent=text;
    parent.append(node);
    return node;
  }
  function link(parent, text, url) {
    const a=el(parent,"a",text);
    a.href=url;
    a.target="_blank";
    a.rel="noopener noreferrer";
  }
  function button(parent, text, fn) {
    const b=el(parent,"button",text);
    b.type="button";
    b.onclick=fn;
    return b;
  }
  function date(raw) {
    if (!raw) return "";
    const time=new Date(raw.replace(" ","T")+"Z");
    return isNaN(time) ? raw : time.toLocaleString("ru-RU",{dateStyle:"short",timeStyle:"short"});
  }
  function updateList(box, count) {
    box.parentElement.querySelector("summary span").textContent=count;
    const opened=new Set(Array.from(box.querySelectorAll("details[open]"),n=>n.dataset.key));
    box.replaceChildren();
    return opened;
  }
  function row(parent, key, label, opened) {
    const item=el(parent,"details");
    item.dataset.key=key;
    item.open=opened.has(key);
    el(item,"summary",label);
    return item;
  }
  function reportList() {
    if (!data) return;
    const opened=updateList(reports,data.reports.length);
    for(const r of data.reports) {
      if(!r.title.toLowerCase().includes(search.value.trim().toLowerCase())) continue;
      const current=data.current===r.id;
      const item=row(reports,r.id,"",opened);
      item.className="knit-entry";
      if(current) item.setAttribute("aria-current","true");
      const title=el(item.querySelector("summary"),"div",(current?"✓ ":"")+r.title);
      el(title,"small",date(r.updated)+" · Чатов: "+r.chats);
      el(title,"small",r.size);
      link(item,"Открыть",r.url);
      if(!current) {
        const owner=shownThread;
        const bind=button(item,"Привязать к этому чату",()=>{
          if(owner && owner===thread()) sync?.("bind",{report_id:r.id});
        });
        bind.disabled=!owner || owner!==thread() || !sync;
        if(bind.disabled) bind.title="Сначала откройте чат";
      }
      button(item,"Переименовать",()=>{
        const title=prompt("Новое название отчёта",r.title)?.trim();
        if(title && title!==r.title) change({action:"rename",report_id:r.id,title});
      });
      button(item,"В архив",()=>{
        if(confirm("Отправить «"+r.title+"» в архив и отвязать от чатов?"))
          change({action:"archive",report_id:r.id});
      });
    }
    if(!reports.children.length) el(reports,"small",search.value?"Совпадений нет":"Отчётов пока нет");
  }
  function claim(parent, item, history=false) {
    const card=el(parent,"article");
    const labels={idea:"Вы · идея", observation:"Вы · наблюдение", finding:"Модель · вывод",
                  decision:"Вы · решение"};
    const label=history ? (item.status==="accepted"?"Принято":"Отклонено") : labels[item.kind];
    el(card,"small",label+" · "+date(item.updated));
    el(card,"div",item.text);
    const origin=(item.title || "Сообщение в чате") + (item.version ? " · версия "+item.version : "");
    if (item.url) link(card,origin,item.url);
    else el(card,"small",origin);
    if(!history) button(card,"Отозвать",()=>{
      if(confirm("Отозвать запись из памяти тетради?")) change({action:"revoke",id:item.id});
    });
  }
  function queue(parent, groups, conflicts, opened, checked) {
    const count=groups.reduce((n,g)=>n+g.items.length, conflicts.length);
    if(!count) return;
    const waiting=row(parent,"pending","Ждут решения: "+count,opened);
    waiting.className="knit-queue";
    for(const item of conflicts) link(waiting,item.text,item.url);
    for(const group of groups) {
      const entry=row(waiting,"queue-"+group.report_id,group.title+" · "+group.items.length,opened);
      const shown=group.items.map(i=>i.id);
      const selected=()=>Array.from(entry.querySelectorAll("input:checked"),el=>Number(el.value));
      for(const item of group.items) {
        const label=el(entry,"label");
        const check=el(label,"input");
        check.type="checkbox";
        check.value=item.id;
        check.dataset.choice=JSON.stringify([group.report_id,group.version,item.id]);
        check.checked=checked.has(check.dataset.choice);
        label.append(document.createTextNode(item.text));
      }
      el(entry,"small","Неотмеченные выводы будут отклонены.");
      const save=button(entry,"Отклонить все",()=>{
        const ids=selected();
        if(!ids.length && !confirm("Отклонить все предложенные выводы этого отчёта?")) return;
        change({action:"decide",report_id:group.report_id,version:group.version,shown,selected:ids});
      });
      entry.onchange=()=>{save.textContent=selected().length?"Сохранить выбранные":"Отклонить все"};
      entry.onchange();
      button(entry,"Скрыть",()=>{entry.open=false});
    }
  }
  function checkedItems(box) {
    return new Set(Array.from(box.querySelectorAll("input:checked"),item=>item.dataset.choice));
  }
  function noteList() {
    if (!data) return;
    const relevant=item=>scope.value==="all" || (data.current && data.current===item.report_id);
    const rows=data.notes.filter(item=>relevant(item) && (!kind.value || item.kind===kind.value));
    const checked=checkedItems(notes), opened=updateList(notes,rows.length);
    queue(notes,data.pending.filter(relevant),[],opened,checked);
    for(const item of rows) claim(notes,item);
    if(!rows.length) el(notes,"small","Записей пока нет");
  }
  function decisionList() {
    const checked=checkedItems(decisions);
    const opened=updateList(decisions,data.choices.length+data.decisions.length+data.history.length);
    queue(decisions,data.pending,data.conflicts,opened,checked);
    for(const item of data.decisions) claim(decisions,item);
    for(const item of data.choices) {
      const card=el(decisions,"article");
      el(card,"small","Спор разрешён · "+date(item.updated));
      el(card,"div",item.text);
      el(card,"small",item.reason);
      link(card,"Основание",item.url);
    }
    if(data.history.length) {
      const details=row(decisions,"history","История выводов · "+data.history.length,opened);
      for(const item of data.history) claim(details,item,true);
    }
    if(!decisions.children.length) el(decisions,"small","Решений пока нет");
  }
  function draw(next) {
    const key=JSON.stringify(next);
    if(key===signature && shownThread===thread()) return;
    shownThread=thread();
    signature=key;
    data=next;
    reportList(); noteList(); decisionList();
  }
  function error(err) {
    notice.textContent=err.message || "Не удалось обновить панели.";
    notice.hidden=false;
  }
  async function change(body) {
    if(busy || shownThread!==thread()) return;
    busy=true;
    reading?.abort();
    const path=endpoint("nav");
    try {
      const r=await fetch(path,{method:"POST",headers:{"X-Knit":"1","Content-Type":"application/json"},
        body:JSON.stringify(body)});
      const result=await r.json();
      if(!r.ok) throw Error(result.detail);
      notice.hidden=true;
      if(path===endpoint("nav")) draw(result);
      previous="";
      sync?.();
    } catch(err) { error(err); }
    finally {
      busy=false;
      if(path!==endpoint("nav")) refresh(true);
    }
  }
  async function refresh(force=false) {
    if (busy || !panel.isConnected || document.hidden || (reading && !force)) return;
    reading?.abort();
    const request=reading=new AbortController(), path=endpoint("nav");
    const timer=setTimeout(()=>request.abort(),10000);
    try {
      const r=await fetch(path,{cache:"no-store",signal:request.signal});
      if(!r.ok) throw Error("Не удалось обновить панели.");
      const result=await r.json();
      if(path===endpoint("nav") && !busy && reading===request && !request.signal.aborted) {
        notice.hidden=true;
        draw(result);
        lastRead=Date.now();
      }
    } catch(err) {
      if(reading===request && !busy && path===endpoint("nav")) {
        previous="";
        error(request.signal.aborted ? Error("Панели не ответили вовремя.") : err);
      }
    } finally {
      clearTimeout(timer);
      if(reading===request) reading=null;
    }
  }
  function attach() {
    const history=document.querySelector("#thread-history");
    const content=history?.closest('[data-sidebar="content"]') || history;
    if(content && content.nextElementSibling!==panel) {
      content.after(panel);
      refresh();
    }
  }
  search.oninput=reportList;
  scope.onchange=kind.onchange=noteList;
  panel.addEventListener("toggle",e=>{ if(e.target.open && Date.now()-lastRead>2000) refresh(); },true);
  window.knitNav={update(state, request) {
    if (!sync && data) { sync=request; reportList(); }
    sync=request;
    const key=JSON.stringify([thread(),state.report_id,state.version,state.findings?.map(i=>i.id)]);
    if(previous!==key || Date.now()-lastRead>10000 || panel.querySelector("details[open]")) refresh(previous!==key);
    previous=key;
  }};
  new MutationObserver(attach).observe(document.body,{childList:true,subtree:true});
  attach();
})();
