// SPDX-License-Identifier: AGPL-3.0-only
// node --test tests/test_report_timer.cjs — synthetic DOM, virtual clock, no network.
const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const code = fs.readFileSync(require.resolve("../knit/report/header.js"), "utf8");
const settle = () => new Promise(resolve => setImmediate(resolve));

function element() {
  const children = new Map();
  return {
    value: "", style: {}, classList: {toggle() {}}, append(child) { if(child) child.isConnected = true; }, remove() { this.isConnected = false; }, before() {}, after() {}, setAttribute() {},
    removeAttribute(key) { delete this[key]; },
    querySelector(selector) {
      if (!children.has(selector)) children.set(selector, element());
      return children.get(selector);
    }
  };
}

function status(id = "alpha", patch = {}) {
  return {
    book: id, report_id: id, reports: [{id, title: id}], enabled: true, version: 3,
    state: "ok", rebuild: {active: false, available: true}, timing: {saved: "14 с"},
    ...patch
  };
}

const running = (id, ms) => status(id, {
  state: "running", rebuild: {active: true}, timing: {stage:"Ждём ответ модели", elapsed_ms:ms}
});

function header() {
  const nodes = [], timers = new Set(), calls = [], alerts = [], nav = [];
  let now = 0;
  function schedule(fn, delay, repeat = false) {
    const task = {fn, at: now+delay, delay, repeat};
    timers.add(task);
    return task;
  }
  async function advance(ms) {
    const end = now + ms;
    while (true) {
      const first = [...timers].sort((a,b) => a.at-b.at)[0];
      if (!first || first.at > end) break;
      now = first.at;
      if (first.repeat) first.at += first.delay;
      else timers.delete(first);
      first.fn();
      await settle();
    }
    now = end;
  }
  const location = {pathname: "/thread/one", hash: ""};
  const document = {head: element(), body: element(), querySelector() {},
    addEventListener(name, fn) { this[name] = fn; },
    createElement() { const n = element(); nodes.push(n); return n; }};
  const window = {addEventListener() {}, alert: message => alerts.push(message),
    knitFindings: () => () => {}, knitNav: {update: state => nav.push(state.report_id)}};
  vm.runInNewContext(code, {window, location, document, AbortController,
    AbortSignal: {timeout(ms) {
      const controller = new AbortController();
      schedule(() => controller.abort(), ms);
      return controller.signal;
    }},
    MutationObserver: class {observe() {}}, performance: {now: () => now},
    setInterval: (fn, delay) => schedule(fn, delay, true),
    setTimeout: schedule, clearTimeout: task => timers.delete(task),
    fetch: (url, opts) => new Promise((resolve,reject) => {
      opts.signal?.addEventListener("abort", () => reject(Error("aborted")), {once: true});
      calls.push({url, opts, async respond(body) {
        resolve({ok: true, status: 200, json: () => body});
        await settle();
      }});
    })
  });
  const node = id => nodes.find(n => n.id === id);
  const panel = node("knit-panel"), timing = node("knit-timing");
  node("knit-report").onclick();
  const wishes = nodes.find(n => n.className === "knit-wishes").querySelector("textarea");
  return {savedChat: node("knit-saved-chat"), calls, nav, alerts, location, advance, timing, wishes, document, frame: panel.querySelector("iframe"),
    status: panel.querySelector("header span"), stage: timing.querySelector("span"),
    elapsed: timing.querySelector("time"), hint: panel.querySelector("p"),
    retry: panel.querySelector("#knit-retry"), stop: panel.querySelector("#knit-stop")};
}

test("repeat invalidates a buffered GET, then stop preserves the version and allows retry", async () => {
  const h = header();
  await h.calls[0].respond(status());
  assert.equal(h.frame.src, "/report/alpha?panel=1");
  await h.advance(3000);
  let release;
  const late = h.calls.at(-1);
  await late.respond(new Promise(resolve => { release = resolve; }));
  h.retry.onclick();
  h.retry.onclick();
  await settle();
  assert.ok(late.opts.signal.aborted);
  assert.equal(h.calls.length, 3);
  assert.equal(h.calls[2].url, "/knit/repeat?thread=one&report_id=alpha");
  await h.calls[2].respond(status("alpha", {rebuild:{active:true}}));
  release(status("stale"));
  await settle();
  assert.deepEqual(h.nav, ["alpha","alpha"]);
  assert.match(h.stage.textContent, /Готовим запрос/);
  assert.equal(h.elapsed.textContent, "");
  assert.equal(h.stop.hidden, false);
  assert.equal(h.retry.disabled, true);
  await h.advance(3000);
  await h.calls.at(-1).respond(running("alpha", 59000));
  assert.equal(h.stage.textContent, "Ждём ответ модели");
  assert.equal(h.elapsed.textContent, "00:59");
  await h.advance(1000);
  assert.equal(h.elapsed.textContent, "01:00");
  h.stop.onclick();
  await settle();
  assert.equal(h.calls.at(-1).url, "/knit/stop?thread=one&report_id=alpha");
  await h.calls.at(-1).respond(status("alpha", {state:"error",
    rebuild:{active:false, available:true, error:"Обновление остановлено. Версия 3 сохранена."},
    timing:{attempt:"1 мин", saved:"14 с"}}));
  assert.equal(h.elapsed.textContent, "");
  assert.equal(h.stop.hidden, true);
  assert.equal(h.retry.disabled, false);
  assert.match(h.hint.textContent, /Версия 3 сохранена/);
  assert.match(h.stage.textContent, /Последняя попытка — 1 мин.*Подготовка версии 3 — 14 с/);
  h.retry.onclick();
  await settle();
  await h.calls.at(-1).respond(running("alpha", 0));
  assert.equal(h.elapsed.textContent, "00:00");
  await h.advance(2000);
  await h.calls.at(-1).respond(status("alpha", {version:4}));
  assert.match(h.status.textContent, /Версия 4/);
  assert.equal(h.elapsed.textContent, "");
  assert.deepEqual(h.calls.filter(c=>c.opts.method==="POST").map(c=>c.url.split("?")[0]),
    ["/knit/repeat","/knit/stop","/knit/repeat"]);
});

test("a hung GET times out, hides stale progress and recovers without repeating a POST", async () => {
  const h = header();
  await h.calls[0].respond(running("alpha", 3599000));
  await h.advance(1000);
  assert.equal(h.elapsed.textContent, "1:00:00");
  await h.advance(10000);
  assert.equal(h.calls.length, 2);
  assert.ok(h.calls[1].opts.signal.aborted);
  assert.match(h.status.textContent, /Нет связи/);
  assert.equal(h.timing.hidden, true);
  assert.equal(h.retry.disabled, true);
  assert.equal(h.stop.hidden, true);
  assert.equal(h.frame.src, "/report/alpha?panel=1");
  await h.advance(1000);
  await h.calls[2].respond(status());
  assert.match(h.status.textContent, /Версия 3/);
  assert.equal(h.timing.hidden, false);
  assert.equal(h.hint.hidden, true);
  assert.equal(h.retry.disabled, false);
  assert.ok(h.calls.every(c => c.opts.method === "GET"));
  assert.deepEqual(h.alerts, []);
});

test("a thread switch and rebinding the same thread reset the active report's clock", async () => {
  const h = header();
  await h.calls[0].respond(running("alpha", 8000));
  await h.advance(3000);
  const old = h.calls.at(-1);
  h.location.pathname = "/thread/two";
  await h.advance(3000);
  assert.ok(old.opts.signal.aborted);
  assert.equal(h.calls.at(-1).url, "/knit/status?thread=two");
  await h.calls.at(-1).respond(status("beta"));
  assert.equal(h.frame.src, "/report/beta?panel=1");
  assert.equal(h.elapsed.textContent, "");
  await h.advance(3000);
  await h.calls.at(-1).respond(running("gamma", 1000));
  assert.equal(h.frame.src, "/report/gamma?panel=1");
  assert.equal(h.elapsed.textContent, "00:01");
  h.stop.onclick();
  await settle();
  assert.equal(h.calls.at(-1).url, "/knit/stop?thread=two&report_id=gamma");
  await h.calls.at(-1).respond(status("gamma"));
  assert.deepEqual(h.nav, ["alpha", "beta", "gamma", "gamma"]);
  assert.deepEqual(h.alerts, []);
});

test("repeat finishing after a chat change cannot paint its result into the new chat", async () => {
  const h = header();
  await h.calls[0].respond(status());
  h.retry.onclick();
  await settle();
  const post = h.calls.at(-1);
  assert.equal(post.opts.method, "POST");
  h.location.pathname = "/thread/two";
  await post.respond(running("alpha", 30000));
  assert.deepEqual(h.nav, ["alpha"]);
  assert.equal(h.elapsed.textContent, "");
  await h.advance(3000);
  assert.equal(h.calls.at(-1).url, "/knit/status?thread=two");
  await h.calls.at(-1).respond(status("beta"));
  assert.deepEqual(h.nav, ["alpha","beta"]);
  assert.equal(h.frame.src, "/report/beta?panel=1");
  assert.deepEqual(h.alerts, []);
});

test("repeat timeout restores polling without charging a second attempt", async () => {
  const h = header();
  await h.calls[0].respond(status());
  h.retry.onclick();
  await settle();
  const post = h.calls.at(-1);
  assert.equal(post.url, "/knit/repeat?thread=one&report_id=alpha");
  await h.advance(11999);
  assert.equal(h.calls.length, 2);
  assert.equal(post.opts.signal.aborted, false);
  await h.advance(1);
  assert.ok(post.opts.signal.aborted);
  assert.match(h.status.textContent, /Нет связи/);
  assert.match(h.hint.textContent, /Повторно запрос не отправляем/);
  assert.equal(h.retry.disabled, true);
  await h.advance(3000);
  assert.equal(h.calls.at(-1).opts.method, "GET");
  await h.calls.at(-1).respond(running("alpha", 12000));
  assert.equal(h.elapsed.textContent, "00:12");
  assert.equal(h.stop.hidden, false);
  assert.equal(h.calls.filter(c => c.opts.method === "POST").length, 1);
  assert.deepEqual(h.alerts, []);
});

test("a hung wishes save cannot post repeat for an abandoned thread", async () => {
  const h = header();
  await h.calls[0].respond(status());
  h.wishes.value = "Коротко";
  h.wishes.oninput();
  h.retry.onclick();
  await settle();
  const save = h.calls.at(-1);
  assert.equal(save.url, "/knit/wishes?thread=one&report_id=alpha");
  h.location.pathname = "/thread/two";
  await h.advance(8000);
  assert.ok(save.opts.signal.aborted);
  assert.equal(h.calls.length, 2);
  assert.deepEqual(h.alerts, []);
});

test("visibility change requests status once when the tab becomes visible", async () => {
  const h = header();
  await h.calls[0].respond(status());
  h.document.hidden = true;
  h.document.visibilitychange();
  await h.advance(6000);
  assert.equal(h.calls.length, 1);
  h.document.hidden = false;
  h.document.visibilitychange();
  h.document.visibilitychange();
  assert.equal(h.calls.length, 2);
  assert.equal(h.calls.at(-1).opts.method, "GET");
  await h.calls.at(-1).respond(running("alpha", 7000));
  assert.equal(h.elapsed.textContent, "00:07");
});

test("stalled thread offers saved messages and removes the link on recovery", async () => {
  const h = header();
  await h.advance(6000);
  assert.equal(h.savedChat.isConnected, false);
  await h.advance(1000);
  assert.equal(h.savedChat.href, "/knit/saved/one");
  assert.equal(h.savedChat.isConnected, true);
  h.location.pathname = "/thread/another";
  await h.advance(1000);
  assert.equal(h.savedChat.isConnected, false);
  h.document.querySelector = s => s.includes("user_message") ? {} : null;
  await h.advance(8000);
  assert.equal(h.savedChat.isConnected, false);
});
