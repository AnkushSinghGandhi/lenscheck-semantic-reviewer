/* The Impact report: "is this change safe?", one page per PR, branch pair, merge or commit.

   One job computes every section (the review, the repo's team rules at the base, accepted findings, the reach
   into the other repos), so they all describe the same commits. Severity always comes from the engine:
   the headline is the PR comment's own verdict, and an other-repo row carries the severity of the change
   that reaches it, never higher. Blast radius is context and has no severity.

   Every changed endpoint opens into its before → after graph, its lines in the diff and the places to read.

   State lives in the URL: #impact?repo=o/n&pr=12 | &base=main&head=feat | &merge=<sha> | &commit=<sha>,
   plus &others=o/a,o/b (or "none") and &f=<route> to open one change; #impact?demo=<id> shows a pre-baked
   example. Mounted by dashboard.html, which provides window.LC; draws with graph.js and diffview.js. */
(function () {
  "use strict";
  const L = window.LC, el = L.el;
  const ORDER = { "🔴": 0, "🟠": 1, "🟡": 2, "🟢": 3 };
  const KEY = { "🔴": "crit", "🟠": "high", "🟡": "med", "🟢": "low" };
  const MODES = [["pr", "PR"], ["branches", "Branches"], ["working", "Working tree"], ["merge", "Merge"], ["commit", "Commit"]];
  const KINDS = [["NEW", "New"], ["CHANGED", "Changed"], ["REMOVED", "Removed"], ["REFACTOR", "Refactor"]];
  const G_CH = { NEW: "ch-new", CHANGED: "ch-changed", REMOVED: "ch-removed", REFACTOR: "ch-refactor" };
  const TABS = [["graph", "Flow graph", "tabs-graph"], ["diff", "Diff", "tabs-diff"], ["where", "Where to look", "tabs-where"]];
  const HOW = { data: "gets changed data", contract: "depends on the changed interface",
                "co-writer": "also writes the same table" };
  const RULE_KIND = { "NEW VIOLATION": ["new", "New violation"], WEAKENING: ["new", "Weakened"],
                      "STILL-VIOLATING": ["gf", "Still violating"], "STILL-OUT": ["gf", "Still outside"],
                      ACCEPTED: ["ok", "Accepted"], RESOLVED: ["ok", "Resolved"] };
  const MAX_OTHERS = 10;      // the default reach check; each extra repo is analyzed in the same job
  let S = null;

  const sev = s => {
    if (!s) return el("span", { class: "note" }, "—");
    const b = L.sevBadge(KEY[s] || s);
    if (KEY[s]) b.dataset.g = "sev-" + KEY[s];
    return b;
  };
  const plain = t => String(t || "").replace(/\\([\\*_[\]|~])/g, "$1").replace(/&lt;/g, "<").replace(/&gt;/g, ">");
  const md = t => String(t || "").replace(/\*([^*]+)\*/g, "$1").replace(/`/g, "");   // the engine's text is markdown
  const worst = (a, b) => (ORDER[a.sev] ?? 9) - (ORDER[b.sev] ?? 9) || String(a.route || "").localeCompare(String(b.route || ""));
  const kindKey = k => String(k || "").split(" ")[0];
  const code = t => el("code", null, t || "");

  function modeOf(p) { return p.demo ? "demo" : p.pr ? "pr" : p.merge ? "merge" : p.commit ? "commit" : p.working ? "working" : "branches"; }
  function complete(p) {
    const m = modeOf(p);
    if (m === "demo") return true;
    return !!p.repo && (m === "pr" ? !!p.pr : m === "merge" ? !!p.merge : m === "commit" ? !!p.commit : m === "working" ? true : !!(p.base && p.head));
  }
  function others() {         // the repos whose reach is checked: chosen, else the other cloned repos
    if (S.p.demo || S.p.others === "none" || (L.mode === "local" && !S.p.others)) return [];   // local: only the repos you pick
    if (S.p.others) return S.p.others.split(",").filter(Boolean);
    return (S.repos || []).filter(r => r.toLowerCase() !== (S.p.repo || "").toLowerCase()).slice(0, MAX_OTHERS);
  }
  function change() {         // what the server is asked for (only the current mode's fields)
    const p = S.p, m = modeOf(p), o = { repo: p.repo };
    if (m === "pr") o.pr = p.pr;
    else if (m === "merge") o.merge = p.merge;
    else if (m === "commit") o.commit = p.commit;
    else if (m === "working") { o.base = p.base || "HEAD"; o.worktree = "1"; }
    else { o.base = p.base; o.head = p.head; }
    return o;
  }
  function path() {
    const q = new URLSearchParams(change());
    const os = others();
    if (os.length) q.set("others", os.join(","));
    return "api/review?" + q;
  }

  /* ---- the picker ---- */
  function modes() {
    const demos = (S.demos || []).length ? [["demo", "Example"]] : [];
    const modes = L.desktop && !L.desktop.isRemote(S.p.repo) ? MODES.filter(([key]) => key !== "pr")
      : MODES.filter(([key]) => key !== "working");
    return L.demoOnly ? demos : demos.concat(modes);
  }
  function clearPrompt() {
    if (S.status.textContent === S.prompt) S.status.textContent = "";
    S.prompt = null;
  }
  function drawPicker() {
    clearPrompt();
    const p = S.p, m = S.mode, box = S.pick;
    box.textContent = "";
    const seg = el("div", { class: "seg", role: "group", "aria-label": "What to review", "data-g": "run-mode" },
      modes().map(([k, label]) => el("button", { type: "button", "aria-pressed": String(k === m),
        onclick: () => { S.mode = k; S.draft = {}; drawPicker(); if (k === "merge") loadMerges(); } }, label)));
    if (m !== "demo") {
      const repo = el("input", { class: "inp", list: "auRepos", placeholder: L.repoHint, "aria-label": "Repository",
                                 autocomplete: "off", value: p.repo || "", "data-g": "repo-path" });
      repo.addEventListener("change", () => {
        const v = repo.value.trim();
        if (v === p.repo) return;
        stop();
        S.p = { repo: v };
        S.refs = null; S.merges = null; S.draft = {}; S.shown = null;
        S.body.textContent = ""; S.status.textContent = "";
        L.setParams("impact", S.p);
        drawPicker(); drawOthers(); loadRefs();
      });
      box.append(L.repoField(repo));
    }
    box.append(seg);
    const refs = S.refs || {}, branches = refs.branches || [];
    // Only explicit edits survive a redraw. Empty controls rendered before refs
    // arrive must not override the default and current branches returned by Git.
    const pick = (key, label, fallback, opts) => {
      const value = S.draft[key] ?? fallback;
      return el("select", { name: key, "aria-label": label, onchange: e => { S.draft[key] = e.target.value; } },
        el("option", { value: "" }, label + "…"), opts.map(([v, t]) => el("option", { value: v, selected: v === value }, t)));
    };
    if (m === "demo") {
      const id = p.demo || S.demos[0]?.id || "";
      box.append(pick("demo", "Example", id, S.demos.map(d => [d.id, d.title || d.id])));
    } else if (m === "pr") {
      const n = el("input", { class: "inp", name: "pr", type: "number", min: "1", placeholder: "PR number", "aria-label": "PR number",
                              value: S.draft.pr ?? p.pr ?? "", style: "width:120px", "data-g": "mode-pr" });
      n.addEventListener("input", () => { S.draft.pr = n.value.trim(); });
      box.append(n);
    } else if (m === "branches") {
      const names = branches.map(b => [b, b]);
      const head = p.head || (refs.current !== refs.default && refs.current) || "";
      box.append(pick("base", "Base", p.base || refs.default || "", names),
        el("span", { class: "note" }, "→"), pick("head", "Head", head, names));
    } else if (m === "merge") {
      const ms = (S.merges || []).map(x => [x.sha, (x.kind === "pr" ? "#" + x.number + " " : "") + (x.title || x.sha).slice(0, 80)]);
      box.append(pick("merge", S.merges ? "Merge" : "Loading merges", p.merge || "", ms));
    } else if (m === "working") {
      const opts = [["HEAD", "HEAD (last commit)"]].concat(branches.map(b => [b, b]),
        (refs.commits || []).map(x => [x.sha, L.shortSha(x.sha) + " " + (x.title || "").slice(0, 80)]));
      box.append(pick("base", "Base", p.base || "HEAD", opts), el("span", { class: "note" }, "→ Working tree"));
    } else {
      const cs = (refs.commits || []).map(x => [x.sha, L.shortSha(x.sha) + " " + (x.title || "").slice(0, 80)]);
      box.append(pick("commit", "Commit", p.commit || "", cs));
    }
    box.append(el("button", { class: "btn pri", type: "submit", "data-g": "run-review" }, "Show report"));
    if (m !== "demo" && complete(p)) box.append(el("button", { class: "btn", type: "button", onclick: refresh }, "Refresh"));
  }

  function drawOthers() {     // which other repos the reach is checked in
    const box = S.othersBox, cands = (S.repos || []).filter(r => r.toLowerCase() !== (S.p.repo || "").toLowerCase());
    box.textContent = "";
    if (S.mode === "demo" || !S.p.repo || !cands.length) return;
    const on = new Set(others());
    box.append(el("span", null, "Also check its reach into"));
    cands.forEach(r => {
      const cb = el("input", { type: "checkbox", checked: on.has(r) });
      cb.addEventListener("change", () => {
        if (cb.checked) on.add(r); else on.delete(r);
        S.p.others = on.size ? [...on].sort().join(",") : "none";
        if (complete(S.p)) show();
      });
      box.append(el("label", { title: r }, cb, " " + (L.desktop ? L.desktop.name(r) : r)));     // the name, not the path
    });
  }

  function loadRefs() {
    if (!S.p.repo || S.mode === "demo") return;
    const mine = S, repo = S.p.repo;
    L.refsOf(repo).then(d => {
      if (S !== mine || S.p.repo !== repo) return;
      S.refs = d;
      if (!d.cloned && L.mode !== "local") S.status.textContent = "Not cloned yet: the first report clones it, which can take a minute.";
      drawPicker();
    });
  }
  function loadMerges() {
    if (!S.p.repo || S.merges) return;
    const mine = S;
    LCJobs.request("api/prs?repo=" + encodeURIComponent(S.p.repo)).then(d => {
      if (S === mine) { S.merges = d.prs || []; drawPicker(); }
    }).catch(() => { if (S === mine) { S.merges = []; drawPicker(); } });
  }

  function go(event) {
    event.preventDefault();
    // Submit the controls on screen, including preselected values that never fired change.
    const p = Object.fromEntries(new FormData(S.pick));
    if (S.mode !== "demo") { p.repo = S.p.repo; p.others = S.p.others; }
    if (S.mode === "working") p.working = "1";
    function missing(message, field) {
      S.status.textContent = S.prompt = message;
      field?.focus();
    }
    if (S.mode !== "demo" && !p.repo) return missing("Choose a repository.", S.pick.querySelector("[data-g=repo-path]"));
    const labels = { base: "a base branch", head: "a head branch", merge: "a merge", commit: "a commit", demo: "an example" };
    for (const field of S.pick.querySelectorAll("select[name]")) {
      if (!field.value) return missing("Choose " + (S.mode === "working" ? "a base revision" : labels[field.name]) + ".", field);
    }
    if (S.mode === "pr" && !/^[1-9][0-9]*$/.test(p.pr)) return missing("Enter a positive PR number.", S.pick.elements.pr);
    S.p = p; S.draft = {};
    drawPicker(); drawOthers(); show();
  }

  /* ---- loading the report (saved result first, refreshed in the background) ---- */
  function stop() { if (S && S.stop) { S.stop(); S.stop = null; } }
  function show() {
    stop();
    L.setParams("impact", S.p);
    S.shown = null; S.body.textContent = "";
    if (S.mode === "demo") {          // a pre-baked review: no job, nothing to refresh
      const mine = S, d = (S.demos || []).find(x => x.id === S.p.demo) || {};
      S.status.textContent = "Loading the example…";
      LCJobs.request("api/review?demo=" + encodeURIComponent(S.p.demo)).then(R => {
        if (S !== mine) return;
        S.status.textContent = "Example review" + (d.title ? ": " + d.title : "") + " (pre-baked, not your code)";
        draw(R);
      }).catch(onError);
      return;
    }
    S.status.textContent = "Loading the saved report…";
    S.stop = LCJobs.show(path(), onView, onError);
  }
  function refresh() {
    if (!complete(S.p) || S.mode === "demo") return;
    stop();
    const mine = S, body = Object.assign({ kind: "review" }, change(), { others: others() });
    LCJobs.refresh(body, path(), onView, onError).then(s => {
      if (typeof s !== "function") return;
      if (S === mine) S.stop = s; else s();
    });
  }
  function onError(e) { if (S) S.status.textContent = "Error: " + e.message; }
  function onView(v) {
    if (!S) return;
    const R = v.data;
    S.status.textContent = LCJobs.note(v) + (R && R.pr ? " · base: " + R.pr.base_from : "");
    const key = v.sha + "|" + v.computed_at;          // a Refresh at the same commit is new data too
    if (R && key !== S.shown) { S.shown = key; S.coverage = null; draw(R); }
    else if (!R) S.body.textContent = "";
  }

  /* ---- the report ---- */
  function card(title, sub, g, ...kids) {
    return el("section", { class: "card" }, el("div", { class: "ch" }, el("div", null, el("h2", { "data-g": g || null }, title),
      sub ? el("p", { class: "sub" }, sub) : null)), ...kids);
  }
  function table(head, rows, empty) {
    if (S.p.demo && head[head.length - 1] === "Look closer") {   // an example has nothing on this server to open
      head = head.slice(0, -1); rows = rows.map(r => r.slice(0, -1));
    }
    if (!rows.length && L.desktop) return el("p", { class: "note ip-empty" }, empty);     // no header row over nothing
    const t = el("table", { class: "t" });
    t.append(el("thead", null, el("tr", null, head.map(h => el("th", { scope: "col" }, h)))));
    const tb = el("tbody");
    rows.forEach(r => tb.append(el("tr", null, r.map(c => el("td", null, c)))));
    if (!rows.length) tb.append(el("tr", null, el("td", { colspan: String(head.length), class: "note" }, empty)));
    t.append(tb);
    return el("div", { class: "tw" }, t);
  }
  // the drill-down contract: what a button needs to open the right view, at the exact commit reviewed
  // (a removed endpoint only exists at the base)
  function rowOf(route, tables, removed) {
    if (S.p.demo) return {};                          // an example: nothing on this server to open
    const R = S.R || {}, at = removed ? R.base : R.worktree ? "" : R.head;
    return { repo: S.p.repo, branch: at || "", route: route, tables: tables || [], others: others(),
             at: at ? S.p.repo + "@" + at : "" };
  }
  // a click on a [data-route] chip (blast list, diff badge) opens that change
  function routeLinks(node) {
    node.addEventListener("click", e => {
      const t = e.target.closest && e.target.closest("[data-route]");
      if (t) { e.preventDefault(); focus(t.dataset.route); }
    });
    return node;
  }

  function draw(R) {
    const b = S.body;
    b.textContent = "";
    S.R = R;
    S.files = R.raw_diff ? LCDiff.parse(R.raw_diff) : [];
    const prior = L.desktop?.previous();
    S.back = prior && prior.key === S.shown ? prior : null;
    if (S.back) S.tab = S.back.tab;
    S.open = new Set(S.back?.open);
    LCGraph.onNode = (loc, node) => source(loc, node.closest(".ip-detail"));
    b.append(headline(R));
    if (L.desktop && !S.p.demo && R.head && R.changes?.length) {
      const overlay = () => L.desktop.library.coverageControls(S, R.head_revision || R.head, () => {
        controls.replaceWith(controls = overlay());
        drawChanges();
      });
      let controls = overlay();
      b.append(controls);
    }
    b.append(changed(R), rules(R), reach(R), blast(R), egress(R), unseen(R), files(R));
    if (S.back) L.desktop.restored();
    else if (S.p.f) focus(S.p.f);
  }

  function headline(R) {
    const v = R.verdict, top = el("section", { class: "card" }), counts = v ? v.counts : {};
    if (!v) (R.changes || []).forEach(c => { counts[c.sev] = (counts[c.sev] || 0) + 1; });
    const tally = ["🔴", "🟠", "🟡", "🟢"].filter(k => counts[k]).map(k =>
      el("span", { class: "chip", "data-g": "sev-" + KEY[k] }, L.dot(KEY[k]), L.SEV[KEY[k]].l + " " + counts[k]));
    if (v) top.append(el("div", { class: "verdict" }, sev(v.sev),       // the comment's emoji becomes the pill
      el("span", { class: "big" }, plain(v.headline).replace(/^(🔴|🟠|🟡|🟢)\s*/u, "")), tally));
    else if (S.p.demo) top.append(el("div", { class: "verdict" }, tally));   // an example baked before verdicts
    else top.append(el("p", { class: "note" }, "Saved by an older version, without a verdict: press Refresh."));
    const range = R.worktree ? "" : R.base && R.head ? R.base + ".." + R.head : "";
    top.append(el("p", { class: "sub" }, [R.title, (R.shortstat || "").trim(), R.title === range ? "" : range]
      .filter(Boolean).join(" · ")));
    if ((R.unread || []).length)          // changed files this Python could not parse: not reviewed, not "unchanged"
      top.append(el("div", { class: "callout" }, "Not read: " + R.unread.length + " changed file" +
        (R.unread.length > 1 ? "s" : "") + " could not be parsed, so " + (R.unread.length > 1 ? "their" : "its") +
        " changes are not reviewed: ", el("code", null, R.unread.slice(0, 5).join(", "))));
    if (R.worktree && (R.skipped || []).length) {
      const n = R.skipped.length;
      top.append(el("div", { class: "callout" }, "Not analyzed: " + n + " untracked file" + (n > 1 ? "s" : "") +
        " the analyzer does not read (not Python, under tests or migrations, or over 1 MB): ",
        el("code", null, R.skipped.slice(0, 5).join(", "))));
    }
    if (R.worktree && !(R.changes || []).length && !R.raw_diff)
      top.append(el("p", { class: "note", "data-empty": "" }, "No changes against " + R.base + "."));
    return top;
  }

  /* what changed: filters, and each row opens into its graph, diff and places to read */
  function changed(R) {
    S.cs = (R.changes || []).slice().sort(worst);
    S.filt = S.back?.filters || { sev: new Set(Object.keys(ORDER)), kind: new Set(KINDS.map(k => k[0])), q: "" };
    S.list = el("div");
    S.filtBox = S.cs.length ? filters() : null;
    const c = card("What changed", "Endpoints and jobs whose behaviour changed, worst first. Open one for its flow " +
      "graph, its lines in the diff and where to look.", "changes-list", S.filtBox, S.list);
    drawChanges();
    return c;
  }
  function filters() {
    const box = el("div", { class: "filters", "data-g": "filters" });
    const n = (pred) => S.cs.filter(pred).length;
    const q = el("input", { class: "inp", type: "search", placeholder: "Search route or reason", "aria-label": "Search changes", value: S.filt.q,
                            style: "min-width:220px", "data-g": "search" });
    q.addEventListener("input", () => { S.filt.q = q.value.trim().toLowerCase(); drawChanges(); });
    const chip = (set, k, label, count, g) => {
      const b = el("button", { type: "button", class: "mv-chip", "aria-pressed": String(set.has(k)), "data-g": g },
        KEY[k] ? L.dot(KEY[k]) : null, label + " ", el("b", null, String(count)));
      b.addEventListener("click", () => {
        if (set.has(k)) set.delete(k); else set.add(k);
        b.setAttribute("aria-pressed", String(set.has(k)));
        drawChanges();
      });
      return b;
    };
    box.append(q, el("div", { class: "mv-chips" }, Object.keys(ORDER).filter(k => n(c => c.sev === k)).map(k =>
      chip(S.filt.sev, k, L.SEV[KEY[k]].l, n(c => c.sev === k), "sev-" + KEY[k]))),
      el("div", { class: "mv-chips" }, KINDS.filter(([k]) => n(c => kindKey(c.kind) === k)).map(([k, label]) =>
        chip(S.filt.kind, k, label, n(c => kindKey(c.kind) === k), G_CH[k]))));
    return box;
  }
  function pass(c) {
    const f = S.filt;
    return f.sev.has(c.sev) && f.kind.has(kindKey(c.kind)) &&
      (!f.q || (c.route + " " + (c.why || "")).toLowerCase().includes(f.q));
  }
  function drawChanges() {
    const list = S.cs.filter(pass), look = !S.p.demo, cols = look ? "7" : "6";   // an example has nothing here to open
    S.list.textContent = "";
    if (!S.cs.length && L.desktop) return S.list.append(el("p", { class: "note ip-empty" }, "No endpoint changed behaviour."));
    const t = el("table", { class: "t" });
    t.append(el("thead", null, el("tr", null, ["", "Severity", "Change", "Endpoint", "Auth", "Why", look ? "Look closer" : null]
      .filter(h => h != null).map(h => el("th", { scope: "col" }, h)))));
    const tb = el("tbody");
    list.forEach(c => {
      const open = S.open.has(c.route);
      const x = el("button", { class: "xbtn", type: "button", "aria-expanded": String(open), "aria-label": "Details of " + c.route },
        open ? "▾" : "▸");
      const row = el("tr", { class: "ip-row", "data-route": c.route },
        el("td", null, x), el("td", null, sev(c.sev)),
        el("td", { "data-g": G_CH[kindKey(c.kind)], style: "white-space:nowrap" }, String(c.kind || "").toLowerCase()),
        el("td", null, code(c.route), S.coverage ? el("div", null, L.desktop.library.coverage(S.coverage, c)) : null),
        el("td", { "data-g": "auth" }, c.auth || ""), el("td", { "data-g": "why" }, md(c.why)),
        look ? el("td", null, L.drillBtns(rowOf(c.route, c.tables, c.kind === "REMOVED ENDPOINT"), ["map", "trace", "shared"])) : null);
      x.addEventListener("click", () => toggle(c));
      tb.append(row);
      if (open) tb.append(el("tr", { class: "detail" }, el("td", { colspan: cols }, detail(c))));
    });
    if (!list.length) tb.append(el("tr", null, el("td", { colspan: cols, class: "note" },
      S.cs.length ? "Nothing matches these filters." : "No endpoint changed behaviour.")));
    t.append(tb);
    S.list.append(el("div", { class: "tw" }, t));
  }
  function toggle(c) {
    if (S.open.has(c.route)) S.open.delete(c.route); else S.open.add(c.route);
    S.p = Object.assign({}, S.p, { f: S.open.has(c.route) ? c.route : "" });
    L.setParams("impact", S.p);                       // the address opens this change: a link to share
    drawChanges();
  }
  function focus(route) {
    const c = (S.cs || []).find(x => x.route === route);
    if (!c) return;
    if (!pass(c)) {            // the filters hide it: clear them, chips and search too
      S.filt = { sev: new Set(Object.keys(ORDER)), kind: new Set(KINDS.map(k => k[0])), q: "" };
      const f = filters();
      S.filtBox.replaceWith(f); S.filtBox = f;
    }
    S.open.add(route);
    S.p = Object.assign({}, S.p, { f: route });
    L.setParams("impact", S.p);
    drawChanges();
    const row = S.list.querySelector('tr.ip-row[data-route="' + CSS.escape(route) + '"]');
    if (row) row.scrollIntoView({ block: "center" });
  }

  function detail(c) {
    const R = S.R || {}, box = el("div", { class: "ip-detail", "data-ref":
      (c.kind === "REMOVED ENDPOINT" ? R.base_revision || R.base : R.head_revision || R.head) || "" });
    const body = el("div");
    const tabs = el("div", { class: "seg", role: "group", "aria-label": "Show" }, TABS.map(([k, label, g]) =>
      el("button", { type: "button", "aria-pressed": String(S.tab === k), "data-g": g,
        onclick: () => { S.tab = k; drawChanges(); } }, label)));
    if (S.coverage) box.append(L.desktop.library.coverage(S.coverage, c, true));
    if (c.detail) box.append(el("p", { class: "note" }, md(c.detail)));
    box.append(tabs, body);
    if (S.tab === "diff") {
      const only = LCDiff.filesOf(c), hl = {};
      only.forEach(p => { const s = LCDiff.linesOf(c, p); if (s.size) hl[p] = s; });
      body.innerHTML = S.files.length ? LCDiff.html(S.files, { only: only, highlight: hl })     // escaped by diffview.js
        : '<p class="note">No diff in this review.</p>';
    } else if (S.tab === "where") {
      body.append(el("div", { class: "mv-detail-list", "data-g": "where" }, (c.investigate || []).map(i =>
        el("button", { type: "button", class: "mv-fact clk", onclick: () => source(i.where, box) },
          el("span", { class: "mv-loc" }, i.where), i.fact))),
        ...(c.unknowns || []).map(u => el("div", { class: "mv-fact mv-unk", "data-g": "unknowns" }, "unresolved: " + u)));
    } else {
      const g = el("div", { class: "mv-graph" });
      g.innerHTML = LCGraph.draw(c.graph);            // every label is escaped by graph.js
      body.append(el("p", { class: "note", "data-g": "diff-legend" }, "Before → after: ",
        el("b", { style: "color:var(--low)" }, "+ new"), " · ", el("b", { style: "color:var(--crit)" }, "− removed"),
        " · unchanged dimmed." + (S.p.demo ? "" : " Click a block for its source.")), g);
    }
    return box;
  }

  /* a fact or graph block: its source at the commit the review read (the base for a removed endpoint) */
  function source(loc, holder) {
    if (!holder) return;
    let box = holder.querySelector(".mv-snippet");
    if (!box) { box = el("div", { class: "mv-snippet" }); holder.append(box); }
    const i = String(loc).lastIndexOf(":"), file = i > 0 ? loc.slice(0, i) : loc, line = i > 0 ? (+loc.slice(i + 1) || 1) : 1;
    box.textContent = "";
    if (S.p.demo || !S.p.repo) { box.append(el("div", { class: "mv-snhead" }, file + ":" + line + " — an example has no source here")); return; }
    const ref = holder.dataset.ref || "HEAD";
    box.append(el("div", { class: "mv-snhead" }, file + ":" + line + " · loading…"));
    LCJobs.request("api/source?repo=" + encodeURIComponent(S.p.repo) + "&ref=" + encodeURIComponent(ref) +
      "&path=" + encodeURIComponent(file) + "&line=" + line).then(d => {
      box.textContent = "";
      if (!d.found) { box.append(L.noSource(file, line, ref, refresh)); box.scrollIntoView({ block: "nearest" }); return; }
      box.append(el("div", { class: "mv-snhead" }, file + ":" + line + " @ " + ref),
        el("div", { class: "mv-sncode" }, d.lines.map((ln, k) => el("div", { class: "mv-snline" + (d.start + k === d.line ? " hl" : "") },
          el("span", { class: "mv-snn" }, String(d.start + k)), el("span", null, ln || " ")))));
      box.scrollIntoView({ block: "nearest" });
    }).catch(err => { box.textContent = ""; box.append(el("div", { class: "mv-snhead" }, file + ":" + line + " — " + err.message)); });
  }

  function rules(R) {
    const fs = (R.invariants || []).filter(f => f.kind !== "HELD");
    const rows = fs.map(f => [
      el("div", { class: "drill" }, f.kind === "ACCEPTED" ? null : sev(f.sev),
        el("span", { class: "st " + (RULE_KIND[f.kind] || ["none"])[0] }, (RULE_KIND[f.kind] || [, f.kind])[1])),
      el("div", null, el("div", null, md(f.stmt || f.id)), f.detail ? el("div", { class: "note" }, md(f.detail)) : null,
        (f.rows || []).length ? el("ul", null, f.rows.slice(0, 20).map(r => el("li", null, code(r[0]),
          r[1] ? " " + r[1] : "", r[2] ? el("span", { class: "note mono" }, " " + r[2]) : null))) : null),
      L.drillBtns({ rule: f.id, repo: S.p.repo }, ["rule"])]);
    (R.guards || []).slice().sort(worst).forEach(g => rows.push([
      el("div", { class: "drill" }, sev(g.sev), el("span", { class: "st gf" }, "Guard " + (g.kind || "changed"))),
      el("div", null, el("div", null, md(g.text)), el("div", { class: "note" }, code(g.route), " ", g.loc || "")),
      L.drillBtns(rowOf(g.route), ["map", "trace"])]));
    return card("Team rules broken or weakened", "Rules from the repo's .lenscheck/invariants.json at the base (the ones " +
      "already agreed), and guards loosened by the change. Accepted findings are shown but don't count.", "inv-alerts",
      R.rules_changed ? el("div", { class: "callout" }, "This change edits the team rules file. It is checked against the " +
        "base's rules; its new rules apply once it is merged.") : null,
      table(["Status", "Rule", "Look closer"], rows,
        R.rules_file === false ? "This repo has no team rules file at the base, and no guard was weakened."
          : "No team rule broken, no guard weakened."));
  }

  function slugOf(name) {         // the cross-repo graph names repos by folder; map them back to the ids picked
    const base = String(name || "").split("@")[0];
    return others().find(o => o.replace(/\/+$/, "").split("/").pop() === base) || "";
  }
  function reach(R) {
    const imp = R.crossrepo_impact;
    if (!imp) return card("Other repos affected", null, "x-impact", el("p", { class: "note ip-empty" },
      S.p.demo ? "Not part of this example." :
      others().length ? "Not checked in this saved report: press Refresh." : "Pick other repos above to check the reach."));
    const as = (imp.affected || []).slice().sort((a, b) => worst(a, b) || a.depth - b.depth);
    return card("Other repos affected", "Each row is rated as the change that reaches it, never higher (— : reached from a " +
      "changed file with no rated change)", "x-impact",
      table(["Severity", "Repo", "Endpoint", "How", "Path", "Look closer"], as.map(a => [
        sev(a.sev), el("span", { class: "mono" }, String(a.repo).split("@")[0]), code(a.handler || a.route),
        el("span", null, HOW[a.kind] || a.kind, a.confidence === "exact" ? null : el("span", { class: "chip", style: "margin-left:6px" }, "verify")),
        el("span", { class: "note" }, (a.path || []).join(" → ").replace(/@([0-9a-f]{7})[0-9a-f]+/g, "@$1")),
        L.drillBtns({ repo: slugOf(a.repo), branch: String(a.repo).split("@")[1] || "", route: a.route }, ["map"])]),
      "The change reaches no endpoint in the other repos."));
  }

  function blast(R) {
    const cs = (R.changes || []).filter(c => c.blast > 0).sort((a, b) => b.blast - a.blast);
    const shared = el("div");
    shared.innerHTML = R.blast_graph ? LCGraph.blast(R.blast_graph) : "";   // escaped by graph.js
    return card("Blast radius", "What two or more of the changed endpoints share: a table, a service or a job. The more " +
      "share it, the further one bug there ripples. Context, not a finding.", "blast",
      routeLinks(shared),
      table(["Changed endpoint", "Shares resources with", "Look closer"], cs.map(c => [
        code(c.route), c.blast + " other endpoint" + (c.blast === 1 ? "" : "s"),
        L.drillBtns(rowOf(c.route, c.tables), ["map", "shared"])]), "Nothing else shares what the change touches."));
  }

  function egress(R) {
    const rows = [];
    (R.contradictions || []).forEach(c => rows.push([sev(c.sev), "intent: " + (c.claim || ""), c.why || ""]));
    (R.egress || []).forEach(e => rows.push([sev(""), "outside call: " + e.dest,
      e.count + " endpoint" + (e.count === 1 ? "" : "s") + " send data here" + (e.status === "ok" ? "" : " (" + e.status + ")")]));
    (R.dependencies || []).forEach(d => rows.push([sev(d.sev), "dependency: " + d.name + " " + (d.old || "new") + " → " + (d.new || "removed"),
      d.unresolved ? "could not scan the new version" : (d.gained || []).length ? "gains: " + d.gained.join(", ") : "no new capability"]));
    return card("Egress and intent", "Where data leaves the app, what the PR title claims vs what changed, and dependency bumps",
      "egress", table(["Severity", "What", "Detail"], rows, "Nothing here."));
  }

  function unseen(R) {
    const cs = (R.changes || []).filter(c => (c.unknowns || []).length);
    return card("Not seen", "What the engine could not resolve statically on the changed endpoints: check these by hand",
      "unknowns", table(["Endpoint", "Unknown"], cs.map(c => [code(c.route), el("ul", null, c.unknowns.map(u => el("li", null, u)))]),
        "Everything on the changed endpoints was resolved."));
  }

  /* the whole change's diff, each file badged with the findings on it (a badge opens that change) */
  function files(R) {
    if (!S.files.length) return card("Files changed", null, "raw-diff", el("p", { class: "note ip-empty" }, "No file changes in this range."));
    const marks = {};
    (R.changes || []).forEach(c => LCDiff.filesOf(c).forEach(p => (marks[p] = marks[p] || []).push({ sev: c.sev, route: c.route })));
    const body = el("div");
    body.innerHTML = LCDiff.html(S.files, { findings: marks });                // escaped by diffview.js
    return card("Files changed", S.files.length + " file" + (S.files.length === 1 ? "" : "s") + ". A badge marks a file a " +
      "finding touches: press it to open that change.", "raw-diff", routeLinks(body));
  }

  /* ---- mount / unmount ---- */
  function mount(host, p) {
    unmount();
    const mode = L.demoOnly ? "demo" : modeOf(p);     // a public demo server shows its examples only
    S = { host: host, p: mode === "demo" ? { demo: p.demo || "", f: p.f || "" }
            : Object.assign({ repo: L.defaultRepo }, p),
          mode: mode, stop: null, refs: null, merges: null, repos: null, demos: [], draft: {}, shown: null,
          tab: "graph", open: new Set() };
    host.textContent = "";
    S.pick = el("form", { class: "ip-pick", "aria-label": "Change to review", novalidate: true,
                          onsubmit: go, oninput: clearPrompt, onchange: clearPrompt });
    S.othersBox = el("div", { class: "ip-others" });
    S.status = el("p", { class: "note", role: "status", "aria-live": "polite" });
    S.body = el("div");
    host.append(S.pick, S.othersBox, S.status, S.body);
    drawPicker();
    const mine = S;
    // Only the local server serves example reviews. The hosted dashboard has no demos route.
    const examples = L.desktop || L.mode === "hosted" ? Promise.resolve({ demos: [] }) : LCJobs.request("api/demos");
    examples.then(d => {
      if (S !== mine) return;
      S.demos = d.demos || [];
      if (S.demos.length) drawPicker();
      if (S.mode !== "demo") return;
      S.p.demo = S.p.demo || (S.demos[0] || {}).id || "";
      if (S.p.demo) show(); else S.status.textContent = "This server has no examples.";
    }).catch(() => { if (S === mine && S.mode === "demo") S.status.textContent = "This server has no examples."; });
    if (S.mode === "demo") return;
    L.repos().then(list => {
      if (S !== mine) return;
      if (!S.p.repo && L.defaultRepo) { S.p.repo = L.defaultRepo; drawPicker(); loadRefs(); }   // known once listed
      S.repos = L.desktop ? L.desktop.openRepos() : list; drawOthers();
      if (complete(S.p)) show();      // after the repo list, so the default "reach into" set is known
      else if (!S.p.repo) S.status.textContent = "Choose a repository.";
    });
    loadRefs();
    if (S.mode === "merge") loadMerges();
  }
  function unmount() { stop(); S = null; }

  window.LCViews = window.LCViews || {};
  window.LCViews.impact = { mount, unmount, capture: () => S?.R ? {
    key: S.shown, filters: S.filt, open: [...S.open], tab: S.tab } : null };
})();
