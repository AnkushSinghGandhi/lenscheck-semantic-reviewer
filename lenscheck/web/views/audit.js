/* Findings: what is risky on these branches now. Every endpoint and team-rule break of each repo and branch, at
   the engine's severity (the review's rule and row shape), with accepted findings shown but not counted,
   NEW against an optional base branch, "shared with" across the picked repos, and a trend line per branch.

   State lives in the URL: #audit?targets=o/a@dev:main,o/b&cross=1&med=1 (a ":base" compares that branch with
   its base). localStorage only remembers the last targets. Mounted by dashboard.html, which provides window.LC. */
(function () {
  "use strict";
  const L = window.LC, el = L.el;
  const KEY = { "🔴": "crit", "🟠": "high", "🟡": "med", "🟢": "low" };
  const STATE = { fresh: ["ok", "Fresh"], stale: ["gf", "Newer commit"], running: ["gf run", "Running"],
                  failed: ["new", "Failed"], missing: ["none", "Not computed"] };
  const STORE = "lenscheck.audit.targets";
  let S = null;

  const verbs = m => (m || []).filter(x => !String(x).startsWith("<")).join(", ");   // "<func>" is not a method
  const spec = t => t.repo + (t.branch ? "@" + t.branch : "") + (t.base ? ":" + t.base : "");
  function parse(text) {
    return (text || "").split(",").map(x => x.trim()).filter(Boolean).map(x => {
      const [main, base] = x.split(":"), i = main.indexOf("@");
      return { repo: i < 0 ? main : main.slice(0, i), branch: i < 0 ? "" : main.slice(i + 1), base: base || "" };
    }).filter(t => L.repoOk(t.repo));
  }
  function save() {
    try { localStorage.setItem(STORE, JSON.stringify(S.targets)); } catch (e) { /* private mode: the URL still has it */ }
    L.setParams("audit", { targets: S.targets.map(spec).join(","), cross: S.cross ? "1" : "", med: S.med ? "1" : "" });
  }
  const path = () => "api/audit?targets=" + encodeURIComponent(S.targets.map(spec).join(",")) + (S.cross ? "&cross=1" : "");

  /* ---- loading ---- */
  function stop() { if (S && S.stop) { S.stop(); S.stop = null; } }
  // which findings are tracked (views/tracked.js): one key per finding, the fields the server's id is made of
  const tkey = (repo, branch, f) => [repo, branch || "", f.kind, f.route, f.handler || "", f.rule || ""].join("|");
  function loadTracked() {
    LCJobs.request("api/tracked").then(d => {
      if (!S) return;
      S.tracked = {};
      (d.items || []).forEach(it => { S.tracked[tkey(it.repo, it.branch, it)] = it; });
      if (S.table) table();
    }).catch(() => { /* an older server: no Track buttons */ });
  }
  function track(f, btn) {
    btn.disabled = true;
    LCJobs.request("api/tracked", { method: "POST", headers: { "Content-Type": "application/json", "X-Lenscheck": "1" },
      body: JSON.stringify({ action: "track", repo: f.repo, branch: f.branch || "", sha: f.sha || "",
        row: { kind: f.kind, route: f.route, handler: f.handler || "", rule: f.rule || "", sev: f.sev, why: f.why || "", loc: f.loc || "" } }) })
      .then(loadTracked).catch(e => { btn.disabled = false; S.err = e.message; draw(); });
  }
  function trackCell(f) {
    if (!S.tracked) return null;
    const it = S.tracked[tkey(f.repo, f.branch, f)];
    if (it) return el("a", { class: "btn ghost", href: L.hashOf("tracked", { status: it.status === "open" ? "" : it.status }),
                             title: "Tracked by " + it.by }, "Tracked · " + it.status);
    return el("button", { class: "btn", type: "button", title: "Follow this finding until a recheck shows it is gone",
                          onclick: ev => track(f, ev.currentTarget) }, "Track");
  }

  function load() {
    stop(); save();
    S.err = "";
    loadTracked();
    if (!S.targets.length) { S.view = null; draw(); return; }
    S.stop = LCJobs.show(path(), v => { if (S) { S.view = v; draw(); refs(v); } }, e => { if (S) { S.err = e.message; draw(); } });
  }
  function refresh(list) {
    stop();
    const mine = S, bodies = list.map(t => ({ kind: "audit", repo: t.repo, branch: t.branch || null }));
    LCJobs.refresh(bodies, path(), v => { if (S) { S.view = v; draw(); refs(v); } }, e => { if (S) { S.err = e.message; draw(); } })
      .then(s => { if (typeof s !== "function") return; if (S === mine) S.stop = s; else s(); });
  }
  function refs(v) {           // branch lists, once a repo is cloned
    ((v && v.targets) || []).forEach(t => {
      if (S.refs[t.repo] || t.state === "missing" || (t.state === "running" && !t.sha)) return;
      S.refs[t.repo] = { branches: [] };
      L.refsOf(t.repo).then(d => { if (S) { S.refs[t.repo] = d; draw(); } });
    });
  }

  /* ---- the page ---- */
  function controls() {
    const box = el("div", { class: "filters", role: "group", "aria-label": "Add a repository" });
    const add = el("input", { class: "inp", list: "auRepos", placeholder: L.repoHint, "aria-label": "Repository",
                              autocomplete: "off" });
    const doAdd = () => {
      const v = add.value.trim();
      if (!L.repoOk(v)) { S.err = "Type a repo: " + L.repoHint; draw(); return; }
      if (!S.targets.some(t => t.repo === v && !t.branch)) S.targets.push({ repo: v, branch: "", base: "" });
      load();
    };
    add.addEventListener("keydown", e => { if (e.key === "Enter") doAdd(); });
    const cross = el("input", { type: "checkbox", checked: S.cross, disabled: S.targets.length < 2 });
    cross.addEventListener("change", () => { S.cross = cross.checked; load(); });
    box.append(L.repoField(add, { onPick: doAdd }), el("button", { class: "btn", type: "button", onclick: doAdd }, "Add repo"),
      el("button", { class: "btn", type: "button", onclick: () => { if (S.targets.length) refresh(S.targets); } }, "Refresh all"),
      el("label", { class: "note", title: "Marks endpoints that write a table another picked repo uses" }, cross,
        " shared tables across these repos"));
    return box;
  }

  function targetRow(t, i, v) {
    const r = S.refs[t.repo] || {}, branches = r.branches || [];
    const pick = (label, value, on, none) => el("select", { "aria-label": label + " of " + t.repo, onchange: e => on(e.target.value) },
      el("option", { value: "" }, none), branches.map(b => el("option", { value: b, selected: b === value }, b)));
    const hist = (v.history || []).slice(-30);
    const note = v.state === "running" ? (v.sha ? "refreshing… showing the saved result" : "analysing… the first run can take a minute")
      : v.state === "failed" && !v.sha ? String(v.error || "failed") : LCJobs.note(Object.assign({}, v, { data: true }));
    return el("div", { class: "au-row" },
      el("span", { class: "repo mono" }, t.repo),
      pick("Branch", t.branch, b => { t.branch = b; load(); }, L.mode !== "local" && r.default ? "default branch: " + r.default : L.branchHint),
      pick("Compare with", t.base, b => { t.base = b; load(); }, "compare with: none"),
      el("span", { class: "st " + (STATE[v.state] || STATE.missing)[0] }, (STATE[v.state] || STATE.missing)[1]),
      hist.length >= 2 ? el("span", { title: "Critical + high over the last " + hist.length + " commits" }, L.spark(hist.map(p => p.crit + p.high))) : null,
      el("span", { class: "when" }, note + (v.base && v.base.state !== "fresh" ? " · base " + (STATE[v.base.state] || STATE.missing)[1].toLowerCase() : "")),
      el("button", { class: "btn", type: "button", onclick: () => refresh([t]) }, "Refresh"),
      el("a", { class: "btn ghost", href: L.drill("map", { repo: t.repo, branch: t.branch }) }, "Map →"),
      el("button", { class: "btn ghost", type: "button", "aria-label": "Remove " + t.repo,
                     onclick: () => { S.targets.splice(i, 1); if (S.targets.length < 2) S.cross = false; load(); } }, "Remove"));
  }

  function visible() {
    const q = S.q.toLowerCase(), all = (S.view && S.view.findings) || [];
    return all.filter(f => (S.med || f.sev !== "🟡") && (S.sev === "all" || f.sev === S.sev) && (!S.onlyNew || f.new) &&
      (!q || [f.route, f.handler, f.repo, f.why, f.app, f.rule].join(" ").toLowerCase().includes(q)));
  }

  function badges(f) {
    return el("div", { class: "drill" },
      f.new ? el("span", { class: "chip acc" }, "New") : null,
      f.accepted ? el("span", { class: "st ok", title: (f.accepted.reason || "") + (f.accepted.by ? " — " + f.accepted.by : "") },
        "Accepted" + (f.accepted.until ? " until " + f.accepted.until : "")) : null,
      f.known ? el("span", { class: "chip", title: "Grandfathered when the rule was confirmed" }, "known exception") : null,
      (f.shared_with || []).map(x => el("span", { class: "chip", title: "table " + x.table }, "shared with " + x.repo + " (" + x.how + ")")));
  }

  function csv() {
    const head = ["severity", "repo", "branch", "kind", "rule", "endpoint", "auth", "why", "location", "new", "accepted"];
    const cell = x => '"' + String(x == null ? "" : x).replace(/"/g, '""') + '"';
    const lines = [head.join(",")].concat(visible().map(f => [KEY[f.sev], f.repo, f.branch || "", f.kind, f.rule || "", f.route,
      f.auth || "", f.why || "", f.loc || "", f.new ? "yes" : "", f.accepted ? f.accepted.reason || "yes" : ""].map(cell).join(",")));
    const a = el("a", { href: URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/csv" })), download: "lenscheck-audit.csv" });
    a.click(); URL.revokeObjectURL(a.href);
  }

  function draw() {
    const host = S.host, V = S.view || {}, byKey = {};
    host.textContent = "";
    (V.targets || []).forEach(t => { byKey[t.repo + "@" + (t.branch || "")] = t; });
    host.append(controls(), el("div", { class: "au-targets" },
      S.targets.map((t, i) => targetRow(t, i, byKey[t.repo + "@" + (t.branch || "")] || {}))));
    if (S.err || V.policy_error) host.append(el("p", { class: "note" }, S.err || "Settings unreadable, so no finding is accepted: " + V.policy_error));
    if (V.throttled) host.append(el("p", { class: "note" }, "Refreshed a moment ago: press Refresh again in a minute."));
    if (!S.targets.length) {
      host.append(el("p", { class: "note" }, "Add a repo above (" + L.repoHint + "). The first scan can take a minute."));
      return;
    }
    if (V.cross && V.cross.state !== "fresh") host.append(el("p", { class: "note" }, "Shared tables: " + LCJobs.note(V.cross)));
    const tot = V.totals || {}, anyBase = S.targets.some(t => t.base);
    // the counts are filters too: press one to list only that severity
    host.append(el("div", { class: "tiles t4" },
      ["🔴", "🟠", "🟡"].map(k => el("button", { class: "card tile", type: "button", "aria-pressed": String(S.sev === k),
        onclick: () => { S.sev = S.sev === k ? "all" : k; if (k === "🟡") S.med = true; save(); draw(); } },
        el("div", { class: "label" }, L.dot(KEY[k]), L.SEV[KEY[k]].l), el("div", { class: "val" }, String(tot[k] || 0)))),
      el("div", { class: "card tile" }, el("div", { class: "label" }, "Repos"), el("div", { class: "val" }, String(S.targets.length)))));
    const q = el("input", { class: "inp", type: "search", placeholder: "Search route, handler, repo, rule or reason",
                            "aria-label": "Search findings", value: S.q });
    q.addEventListener("input", () => { S.q = q.value; table(); });
    const sevs = [["all", "All"], ["🔴", "Critical"], ["🟠", "High"]].concat(S.med ? [["🟡", "Medium"]] : []);
    const med = el("input", { type: "checkbox", checked: S.med });
    med.addEventListener("change", () => { S.med = med.checked; if (!S.med && S.sev === "🟡") S.sev = "all"; save(); draw(); });
    const only = el("input", { type: "checkbox", checked: S.onlyNew });
    only.addEventListener("change", () => { S.onlyNew = only.checked; table(); });
    host.append(el("div", { class: "filters", role: "group", "aria-label": "Findings filters" },
      el("div", { class: "seg" }, sevs.map(([k, label]) => el("button", { type: "button", "aria-pressed": String(S.sev === k),
        onclick: () => { S.sev = k; draw(); } }, KEY[k] ? L.dot(KEY[k]) : null, label))),
      el("label", { class: "note" }, med, " Show medium"),
      anyBase ? el("label", { class: "note" }, only, " Only new") : null,
      q, el("button", { class: "btn", type: "button", onclick: csv }, "Export CSV")));
    S.table = el("div");
    host.append(S.table);
    table();
  }

  function table() {
    const box = S.table, list = visible(), all = (S.view && S.view.findings) || [];
    box.textContent = "";
    const t = el("table", { class: "t" });
    t.append(el("thead", null, el("tr", null, ["Severity", "Repo · branch", "Endpoint", "Auth", "Why", "Location", "Look closer"]
      .map(h => el("th", { scope: "col" }, h)))));
    const tb = el("tbody");
    list.forEach(f => tb.append(el("tr", { style: f.accepted ? "opacity:.6" : null },
      el("td", null, L.sevBadge(KEY[f.sev])),
      el("td", { class: "mono" }, f.repo + (f.branch ? " · " + f.branch : "")),
      el("td", null, el("code", null, ((f.kind === "rule" ? "" : verbs(f.methods) + " ") + (f.route || "")).trim()),
        f.kind === "rule" ? el("div", { class: "note" }, "team rule " + f.rule) : null),
      el("td", null, f.auth || ""),
      el("td", null, f.why || "", badges(f)),
      el("td", { class: "mono" }, f.loc || ""),
      el("td", null, L.drillBtns({ repo: f.repo, branch: f.branch, route: f.route, tables: f.tables || [], rule: f.rule,
        at: f.branch ? f.repo + "@" + f.branch : "",
        others: S.targets.filter(x => x.repo !== f.repo).map(x => x.repo) }, ["map", "trace", "shared", "rule"]), trackCell(f)))));
    if (!list.length) tb.append(el("tr", null, el("td", { colspan: "7", class: "note" },
      all.length ? "No matches." : ((S.view && (S.view.targets || []).some(x => x.state === "running")) ? "Analysing…" : "Nothing critical or high found."))));
    t.append(tb);
    box.append(el("div", { class: "card" }, el("div", { class: "ch" }, el("div", null, el("h2", null, "Findings"),
      el("p", { class: "sub" }, "Endpoints and team-rule breaks, worst first, at the engine's severity (same as the PR comment). " +
        "Accepted ones are listed but not counted."))), el("div", { class: "tw" }, t)));
  }

  /* ---- mount / unmount ---- */
  function mount(host, p) {
    unmount();
    let remembered = [];
    try { remembered = (JSON.parse(localStorage.getItem(STORE) || "[]") || []).filter(t => t && typeof t.repo === "string"); }
    catch (e) { /* nothing remembered */ }
    S = { host: host, targets: p.targets ? parse(p.targets) : remembered.map(t => ({ repo: t.repo, branch: t.branch || "", base: t.base || "" })),
          cross: p.cross === "1", med: p.med === "1", sev: "all", q: "", onlyNew: false, view: null, refs: {}, stop: null, err: "",
          tracked: null };
    // nothing chosen yet: start with the repos the dashboard already watches (the server takes at most 20)
    // shortcut: they are remembered like a manual choice, so a repo monitored later is not added; removing them all reseeds
    if (!S.targets.length) S.targets = (L.monitored || []).slice(0, 20).map(repo => ({ repo: repo, branch: "", base: "" }));
    if (!S.targets.length && L.defaultRepo) S.targets = [{ repo: L.defaultRepo, branch: "", base: "" }];
    L.repos();
    load();
  }
  function unmount() { stop(); S = null; }

  window.LCViews = window.LCViews || {};
  window.LCViews.audit = { mount: mount, unmount: unmount };
})();
