// SPDX-License-Identifier: AGPL-3.0-only
// node --test tests/test_report_nav.cjs — no browser, network or dependencies.
const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const code = fs.readFileSync(require.resolve("../knit/report/nav.js"), "utf8");

function element(tag = "") {
  return {
    tag, children: [], dataset: {}, value: "", isConnected: true,
    append(node) { this.children.push(node); },
    setAttribute() {}, addEventListener() {},
    replaceChildren() { this.children = []; },
    descendants() { return this.children.flatMap(n => [n, ...n.descendants()]); },
    querySelector(selector) { return this.descendants().find(n => n.tag === selector); },
    querySelectorAll(selector) {
      return this.descendants().filter(n => selector === "input:checked" && n.checked);
    }
  };
}

test("A late response cannot change threads or reset choices in the same version", async () => {
  const panel = element(), reports = element(), notes = element(), decisions = element();
  for (const list of [reports, notes, decisions]) list.parentElement = {querySelector: element};
  const controls = {"#knit-reports>div": reports, "#knit-notes>div": notes,
                    "#knit-decisions>div": decisions, input: element(), "[role=status]": element()};
  panel.querySelector = s => controls[s];
  panel.querySelectorAll = () => [{value: "all"}, element()];
  const location = {pathname: "/"}, window = {}, calls = [], pending = [];
  const document = {head: element(), querySelector() {}, createTextNode: element,
    createElement: tag => tag === "nav" ? panel : element(tag)};
  vm.runInNewContext(code, {window, location, document, AbortController, setTimeout, clearTimeout,
    MutationObserver: class {observe() {}},
    fetch: (url, opts) => new Promise(resolve => pending.push({url, opts, resolve}))});
  const update = (id, version = 1) => {
    location.pathname = id ? "/thread/" + id : "/";
    window.knitNav.update({version}, action => calls.push(action));
    return pending.at(-1);
  };
  async function reply(request, title, version = 1) {
    request.resolve({ok: true, json: async () => ({
      current: null, reports: [{id:"r", title}], notes: [], decisions: [], choices: [], history: [],
      conflicts: [], pending: [{report_id: "r", version, title, items: [{id:1, text:"One"}]}]
    })});
    await new Promise(resolve => setImmediate(resolve));
  }
  await reply(update(""), "Report");
  assert.ok(reports.querySelector("button").disabled);
  const old = update("old"), current = update("new");
  assert.ok(old.opts.signal.aborted);
  assert.equal(current.url, "/knit/nav?thread=new");
  await reply(current, "Report");
  assert.equal(reports.querySelector("button").disabled, false);
  await reply(old, "Obsolete");
  assert.equal(reports.querySelector("div").textContent, "Report");
  notes.querySelector("input").checked = true;
  await reply(update("other"), "Renamed");
  assert.ok(notes.querySelector("input").checked);
  assert.equal(notes.querySelector("button").textContent, "Сохранить выбранные");
  await reply(update("other", 2), "Renamed", 2);
  assert.equal(notes.querySelector("input").checked, false);
  assert.deepEqual(calls, []);
  const bind = reports.querySelector("button");
  bind.onclick();
  location.pathname = "/thread/changed";
  bind.onclick();
  assert.deepEqual(calls, ["bind"]);
  assert.ok(pending.every(r => !r.opts.method)); // all menu refreshes were GETs
});
