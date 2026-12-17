/* The Impact report: "is this change safe?", one page per PR, branch pair, merge or commit.

   One job computes every section (the review, the repo's team rules at head, accepted findings, the reach
   into the other repos), so they all describe the same commits. Severity always comes from the engine:
   the headline is the PR comment's own verdict, and an other-repo row carries the severity of the change
   that reaches it, never higher. Blast radius is context and has no severity.

   State lives in the URL: #impact?repo=o/n&pr=12 | &base=main&head=feat | &merge=<sha> | &commit=<sha>,
   plus &others=o/a,o/b (or "none"). Mounted by dashboard.html, which provides window.LC. */
(function () {
  "use strict";
  const L = window.LC, el = L.el;
  const ORDER = { "🔴": 0, "🟠": 1, "🟡": 2, "🟢": 3 };
  const KEY = { "🔴": "crit", "🟠": "high", "🟡": "med", "🟢": "low" };
  const MODES = [["pr", "PR"], ["branches", "Branches"], ["merge", "Merge"], ["commit", "Commit"]];
  const HOW = { data: "gets changed data", contract: "depends on the changed interface",
                "co-writer": "also writes the same table" };
  const RULE_KIND = { "NEW VIOLATION": ["new", "New violation"], WEAKENING: ["new", "Weakened"],
                      "STILL-VIOLATING": ["gf", "Still violating"], "STILL-OUT": ["gf", "Still outside"],
                      ACCEPTED: ["ok", "Accepted"], RESOLVED: ["ok", "Resolved"] };
  const MAX_OTHERS = 10;      // the default reach check; each extra repo is analyzed in the same job
  let S = null;

  const sev = s => s ? L.sevBadge(KEY[s] || s) : el("span", { class: "note" }, "—");
  const plain = t => String(t || "").replace(/\\([\\*_[\]|~])/g, "$1").replace(/&lt;/g, "<").replace(/&gt;/g, ">");
  const md = t => String(t || "").replace(/\*([^*]+)\*/g, "$1").replace(/`/g, "");   // the engine's text is markdown
  const worst = (a, b) => (ORDER[a.sev] ?? 9) - (ORDER[b.sev] ?? 9) || String(a.route || "").localeCompare(String(b.route || ""));

  function modeOf(p) { return p.pr ? "pr" : p.merge ? "merge" : p.commit ? "commit" : "branches"; }
  function complete(p) {
    const m = modeOf(p);
    return !!p.repo && (m === "pr" ? !!p.pr : m === "merge" ? !!p.merge : m === "commit" ? !!p.commit : !!(p.base && p.head));
  }
  function others() {         // the repos whose reach is checked: chosen, else the other cloned repos
    if (S.p.others === "none" || (L.mode === "local" && !S.p.others)) return [];   // local: only the repos you pick
    if (S.p.others) return S.p.others.split(",").filter(Boolean);
    return (S.repos || []).filter(r => r.toLowerCase() !== (S.p.repo || "").toLowerCase()).slice(0, MAX_OTHERS);
  }
  function change() {         // what the server is asked for (only the current mode's fields)
    const p = S.p, m = modeOf(p), o = { repo: p.repo };
    if (m === "pr") o.pr = p.pr;
    else if (m === "merge") o.merge = p.merge;
    else if (m === "commit") o.commit = p.commit;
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
  function drawPicker() {
    const p = S.p, m = S.mode, box = S.pick;
    box.textContent = "";
    const repo = el("input", { class: "inp", list: "auRepos", placeholder: L.repoHint, "aria-label": "Repository",
                               autocomplete: "off", value: p.repo || "" });
    repo.addEventListener("change", () => {
      const v = repo.value.trim();
      if (v === p.repo) return;
      S.p = { repo: v };
      S.refs = null; S.merges = null;
      drawPicker(); drawOthers(); loadRefs();
    });
    const seg = el("div", { class: "seg", role: "group", "aria-label": "What to review" },
      MODES.map(([k, label]) => el("button", { type: "button", "aria-pressed": String(k === m),
        onclick: () => { S.mode = k; drawPicker(); if (k === "merge") loadMerges(); } }, label)));
    box.append(repo, seg);
    const refs = S.refs || {}, branches = refs.branches || [];
    const pick = (label, value, opts, on) => el("select", { "aria-label": label, onchange: e => on(e.target.value) },
      el("option", { value: "" }, label + "…"), opts.map(([v, t]) => el("option", { value: v, selected: v === value }, t)));
    if (m === "pr") {
      const n = el("input", { class: "inp", type: "number", min: "1", placeholder: "PR number", "aria-label": "PR number",
                              value: p.pr || "", style: "width:120px" });
      n.addEventListener("input", () => { S.draft = { pr: n.value.trim() }; });
      n.addEventListener("keydown", e => { if (e.key === "Enter") go(); });
      box.append(n);
    } else if (m === "branches") {
      const names = branches.map(b => [b, b]);
      const base = (S.draft && S.draft.base) || p.base || refs.default || "";
      const head = (S.draft && S.draft.head) || p.head || (refs.current !== refs.default && refs.current) || "";   // local: your branch
      box.append(pick("Base", base, names, v => { S.draft = Object.assign({}, S.draft, { base: v }); }),
        el("span", { class: "note" }, "→"),
        pick("Head", head, names, v => { S.draft = Object.assign({}, S.draft, { head: v }); }));
      S.draft = Object.assign({ base: base, head: head }, S.draft);
    } else if (m === "merge") {
      const ms = (S.merges || []).map(x => [x.sha, (x.kind === "pr" ? "#" + x.number + " " : "") + (x.title || x.sha).slice(0, 80)]);
      box.append(pick(S.merges ? "Merge" : "Loading merges", p.merge || "", ms, v => { S.draft = { merge: v }; }));
    } else {
      const cs = (refs.commits || []).map(x => [x.sha, L.shortSha(x.sha) + " " + (x.title || "").slice(0, 80)]);
      box.append(pick("Commit", p.commit || "", cs, v => { S.draft = { commit: v }; }));
    }
    box.append(el("button", { class: "btn pri", type: "button", onclick: go }, "Show report"));
    if (complete(p)) box.append(el("button", { class: "btn", type: "button", onclick: refresh }, "Refresh"));
  }

  function drawOthers() {     // which other repos the reach is checked in
    const box = S.othersBox, cands = (S.repos || []).filter(r => r.toLowerCase() !== (S.p.repo || "").toLowerCase());
    box.textContent = "";
    if (!S.p.repo || !cands.length) return;
    const on = new Set(others());
    box.append(el("span", null, "Reach into:"));
    cands.forEach(r => {
      const cb = el("input", { type: "checkbox", checked: on.has(r) });
      cb.addEventListener("change", () => {
        if (cb.checked) on.add(r); else on.delete(r);
        S.p.others = on.size ? [...on].sort().join(",") : "none";
        if (complete(S.p)) show();
      });
      box.append(el("label", null, cb, " " + r));
    });
  }

  function loadRefs() {
    if (!S.p.repo) return;
    const mine = S;
    L.refsOf(S.p.repo).then(d => {
      if (S !== mine) return;
      S.refs = d;
      if (!d.cloned) S.status.textContent = "Not cloned yet: the first report clones it, which can take a minute.";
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

  function go() {
    const d = S.draft || {}, m = S.mode, p = { repo: S.p.repo, others: S.p.others };
    if (m === "pr") p.pr = (d.pr || S.p.pr || "").replace(/^#/, "");
    else if (m === "merge") p.merge = d.merge || S.p.merge;
    else if (m === "commit") p.commit = d.commit || S.p.commit;
    else { p.base = d.base || S.p.base; p.head = d.head || S.p.head; }
    if (!complete(p)) { S.status.textContent = "Pick a repo and a change first."; return; }
    if (m === "pr" && !/^[1-9][0-9]*$/.test(p.pr)) { S.status.textContent = "A PR number is digits only."; return; }
    S.p = p; S.draft = null;
    drawPicker(); show();
  }

  /* ---- loading the report (saved result first, refreshed in the background) ---- */
  function stop() { if (S && S.stop) { S.stop(); S.stop = null; } }
  function show() {
    stop();
    L.setParams("impact", S.p);
    S.shown = null; S.body.textContent = "";
    S.status.textContent = "Loading the saved report…";
    S.stop = LCJobs.show(path(), onView, onError);
  }
  function refresh() {
    if (!complete(S.p)) return;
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
    if (R && key !== S.shown) { S.shown = key; draw(R); }
    else if (!R) S.body.textContent = "";
  }

  /* ---- the report ---- */
  function card(title, sub, ...kids) {
    return el("section", { class: "card" }, el("div", { class: "ch" }, el("div", null, el("h2", null, title),
      sub ? el("p", { class: "sub" }, sub) : null)), ...kids);
  }
  function table(head, rows, empty) {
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
    const R = S.R || {}, at = removed ? R.base : R.head;
    return { repo: S.p.repo, branch: at || "", route: route, tables: tables || [], others: others(),
             at: at ? S.p.repo + "@" + at : "" };
  }
  const code = t => el("code", null, t || "");

  function draw(R) {
    const b = S.body;
    b.textContent = "";
    S.R = R;
    b.append(headline(R), changed(R), rules(R), reach(R), blast(R), egress(R), unseen(R));
  }

  function headline(R) {
    const v = R.verdict, top = el("section", { class: "card" });
    if (!v) top.append(el("p", { class: "note" }, "Saved by an older version, without a verdict: press Refresh."));
    else top.append(el("div", { class: "verdict" }, sev(v.sev),       // the comment's emoji becomes the pill
      el("span", { class: "big" }, plain(v.headline).replace(/^(🔴|🟠|🟡|🟢)\s*/u, "")),
      ["🔴", "🟠", "🟡", "🟢"].filter(k => v.counts[k]).map(k =>
        el("span", { class: "chip" }, L.dot(KEY[k]), L.SEV[KEY[k]].l + " " + v.counts[k]))));
    const range = R.base && R.head ? R.base + ".." + R.head : "";
    top.append(el("p", { class: "sub" }, [R.title, (R.shortstat || "").trim(), R.title === range ? "" : range]
      .filter(Boolean).join(" · ")));
    return top;
  }

  function changed(R) {
    const cs = (R.changes || []).slice().sort(worst);
    return card("What changed", "Endpoints and jobs whose behaviour changed, worst first",
      table(["Severity", "Change", "Endpoint", "Auth", "Why", "Look closer"], cs.map(c => [
        sev(c.sev), String(c.kind || "").toLowerCase(), code(c.route), c.auth || "", md(c.why),
        L.drillBtns(rowOf(c.route, c.tables, c.kind === "REMOVED ENDPOINT"), ["map", "trace", "shared"])]),
      "No endpoint changed behaviour."));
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
      "already agreed), and guards loosened by the change. Accepted findings are shown but don't count.",
      R.rules_changed ? el("div", { class: "callout" }, "This change edits the team rules file. It is checked against the " +
        "base's rules; its new rules apply once it is merged.") : null,
      table(["Status", "Rule", "Look closer"], rows,
        R.rules_file === false ? "This repo has no team rules file at the base, and no guard was weakened."
          : "No team rule broken, no guard weakened."));
  }

  function slugOf(name) {         // the cross-repo graph names repos by folder; map them back to owner/name
    const base = String(name || "").split("@")[0];
    return others().find(o => o.split("/")[1] === base) || "";
  }
  function reach(R) {
    const imp = R.crossrepo_impact;
    if (!imp) return card("Other repos affected", null, el("p", { class: "note" },
      others().length ? "Not checked in this saved report: press Refresh." : "Pick other repos above to check the reach."));
    const as = (imp.affected || []).slice().sort((a, b) => worst(a, b) || a.depth - b.depth);
    return card("Other repos affected", "Each row is rated as the change that reaches it, never higher (— : reached from a " +
      "changed file with no rated change)",
      table(["Severity", "Repo", "Endpoint", "How", "Path", "Look closer"], as.map(a => [
        sev(a.sev), el("span", { class: "mono" }, String(a.repo).split("@")[0]), code(a.handler || a.route),
        el("span", null, HOW[a.kind] || a.kind, a.confidence === "exact" ? null : el("span", { class: "chip", style: "margin-left:6px" }, "verify")),
        el("span", { class: "note" }, (a.path || []).join(" → ").replace(/@([0-9a-f]{7})[0-9a-f]+/g, "@$1")),
        L.drillBtns({ repo: slugOf(a.repo), branch: String(a.repo).split("@")[1] || "", route: a.route }, ["map"])]),
      "The change reaches no endpoint in the other repos."));
  }

  function blast(R) {
    const cs = (R.changes || []).filter(c => c.blast > 0).sort((a, b) => b.blast - a.blast);
    return card("Blast radius", "Other endpoints of this repo that share a table, cache key, task or destination " +
      "with a changed one. Context, not a finding.",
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
      table(["Severity", "What", "Detail"], rows, "Nothing here."));
  }

  function unseen(R) {
    const cs = (R.changes || []).filter(c => (c.unknowns || []).length);
    return card("Not seen", "What the engine could not resolve statically on the changed endpoints: check these by hand",
      table(["Endpoint", "Unknown"], cs.map(c => [code(c.route), el("ul", null, c.unknowns.map(u => el("li", null, u)))]),
        "Everything on the changed endpoints was resolved."));
  }

  /* ---- mount / unmount ---- */
  function mount(host, p) {
    unmount();
    S = { host: host, p: Object.assign({ repo: L.mode === "local" ? L.defaultRepo : "" }, p), mode: modeOf(p), stop: null, refs: null, merges: null, repos: null,
          draft: null, shown: null };
    host.textContent = "";
    S.pick = el("div", { class: "ip-pick", role: "group", "aria-label": "Change to review" });
    S.othersBox = el("div", { class: "ip-others" });
    S.status = el("p", { class: "note", role: "status", "aria-live": "polite" });
    S.body = el("div");
    host.append(S.pick, S.othersBox, S.status, S.body);
    drawPicker();
    const mine = S;
    L.repos().then(list => {
      if (S !== mine) return;
      S.repos = list; drawOthers();
      if (complete(S.p)) show();      // after the repo list, so the default "reach into" set is known
      else S.status.textContent = "Pick a repo and a change above.";
    });
    loadRefs();
    if (S.mode === "merge") loadMerges();
  }
  function unmount() { stop(); S = null; }

  window.LCViews = window.LCViews || {};
  window.LCViews.impact = { mount: mount, unmount: unmount };
})();
