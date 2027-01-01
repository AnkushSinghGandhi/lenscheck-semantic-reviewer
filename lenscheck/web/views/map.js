/* The Repo map: every endpoint, task, command and signal of one repo and branch, grouped by app, worst first.
   Native port of map.html (which stays for local `lenscheck serve` and `map --html`); both draw the endpoint
   graph with graph.js.

   State lives in the URL: #map?repo=o/n&branch=dev&q=orders/. A `q` that names one endpoint's route opens it.
   Mounted by dashboard.html, which provides window.LC. */
(function () {
  "use strict";
  const L = window.LC, el = L.el;
  const SEV = ["🔴", "🟠", "🟡", "🟢"];
  const KEY = { "🔴": "crit", "🟠": "high", "🟡": "med", "🟢": "low" };
  const FILTERS = [["all", "All"], ["🔴", "Critical"], ["🟠", "High"], ["open", "Open"], ["write", "Writes"], ["pii", "PII"],
                   ["external", "External"], ["async", "Async"], ["cache", "Cache"], ["enqueues", "Enqueues a task"]];
  const KINDS = ["http", "task", "command", "signal"];
  const KIND_WORD = { http: "HTTP", task: "tasks", command: "commands", signal: "signals" };
  const KIND_LBL = { http: "HTTP", task: "Tasks", command: "Commands", signal: "Signals" };
  const RISKY = ["open", "write", "pii"];
  const STATE = { changed: "Changed since review", no_change: "No change since review", needs_recheck: "Needs recheck",
    not_observed: "No longer observed", map_needed: "Map update needed", branch_switched: "Branch changed" };
  let S = null;

  const kindOf = e => e.kind || "http";
  const has = (e, ...t) => t.every(x => e.tags.includes(x));

  function matches(e) {
    const f = S.filter;
    if ((f === "🔴" || f === "🟠") && e.sev !== f) return false;
    if (f === "unauth-write" && !has(e, "open", "write")) return false;
    if (f === "pii-egress" && !has(e, "pii", "external")) return false;
    if (["open", "write", "pii", "external", "async", "cache"].includes(f) && !e.tags.includes(f)) return false;
    if (f === "enqueues" && !(e.enqueues || []).length) return false;
    if (!S.kinds.has(kindOf(e))) return false;
    const q = S.q.trim().toLowerCase();
    if (!q) return true;
    return [e.route, e.handler, e.auth, e.why || "", e.tags.join(" "), kindOf(e), (e.methods || []).join(" "),
            (e.enqueues || []).map(x => x.task + " " + x.writes.join(" ")).join(" "),
            e.graph.nodes.map(n => n.label).join(" ")].join(" ").toLowerCase().includes(q);
  }

  /* ---- picker ---- */
  function drawPicker() {
    const box = S.pick;
    box.textContent = "";
    const repo = el("input", { class: "inp", list: "auRepos", placeholder: L.repoHint, "aria-label": "Repository",
                               autocomplete: "off", value: S.p.repo || "" });
    const branch = el("input", { class: "inp", list: "mvRefs", "aria-label": "Branch",   // which branch an empty field reads
                                 placeholder: L.mode !== "local" && S.refs && S.refs.default ? "default branch: " + S.refs.default : L.branchHint,
                                 autocomplete: "off", value: S.p.branch || "" });
    const refs = el("datalist", { id: "mvRefs" }, ((S.refs && S.refs.branches) || []).map(b => el("option", { value: b })));
    const go = () => {
      const r = repo.value.trim();
      if (!L.repoOk(r)) { S.status.textContent = "Type a repo: " + L.repoHint; return; }
      const b = r === S.p.repo ? branch.value.trim() : "";
      if (L.desktop && (r !== S.p.repo || b !== S.p.branch)) {
        location.hash = L.hashOf("map", { repo: r, branch: b, working: !b ? "1" : null, q: r === S.p.repo ? S.q : "" });
        return;
      }
      S.p = { repo: r, branch: b, q: r === S.p.repo ? S.q : "" };
      S.q = S.p.q;
      if (r !== (S.refs && S.refs.repo)) loadRefs();
      drawPicker(); show();
    };
    repo.addEventListener("change", go);
    branch.addEventListener("change", go);
    if (L.desktop) {      // the repository tabs choose the repo; a typed branch applies on Enter or leaving the field
      box.append(el("label", { class: "mv-branch" }, "Branch", branch), refs);
      if (S.p.repo) box.append(el("button", { class: "btn", type: "button", onclick: refresh }, "Refresh"),
        el("button", { class: "btn ghost", type: "button", onclick: seed, title: "A starter team-rules file from this map" }, "Download rule seed"));
      return;
    }
    box.append(L.repoField(repo), branch, refs, el("button", { class: "btn pri", type: "button", onclick: go }, "Show"));
    if (S.p.repo) box.append(el("button", { class: "btn", type: "button", onclick: refresh }, "Refresh"),
      el("button", { class: "btn ghost", type: "button", onclick: seed, title: "A starter team-rules file from this map" }, "Download rule seed"));
  }
  function loadRefs() {
    const mine = S, repo = S.p.repo;
    if (!repo) return;
    L.refsOf(repo).then(d => { if (S === mine && S.p.repo === repo) { S.refs = Object.assign({ repo }, d); drawPicker(); } });
  }

  /* ---- loading ---- */
  const path = () => "api/map?repo=" + encodeURIComponent(S.p.repo) + (S.p.branch ? "&branch=" + encodeURIComponent(S.p.branch) : "");
  function stop() { if (S && S.stop) { S.stop(); S.stop = null; } }
  function show() {
    stop();
    S.coverage = null; S.data = null; S.shown = null; S.body.textContent = "";
    params();
    if (L.desktop) loadBookmarks();
    if (!S.p.repo) { S.status.textContent = "Pick a repo (or press Map → on a repo row) to see its map."; return; }
    S.status.textContent = "Loading the saved map…";
    const cached = L.desktop && S.back;
    S.stop = LCJobs.show(path() + (cached ? "&cached=1" : ""), onView,
      e => { if (S) S.status.textContent = "Error: " + e.message; });
  }
  function refresh() {
    if (!S.p.repo) return;
    stop();
    const mine = S;
    LCJobs.refresh({ kind: "map", repo: S.p.repo, branch: S.p.branch || null }, path(),
      v => { if (S === mine) onView(v); },
      e => { if (S === mine) S.status.textContent = "Error: " + e.message; })
      .then(s => { if (typeof s !== "function") return; if (S === mine) S.stop = s; else s(); });
  }
  function onView(v) {
    if (!S) return;
    S.status.textContent = L.desktop && v.state === "missing"
      ? "This saved map is no longer available. Select Refresh to run a new analysis." : LCJobs.note(v);
    const key = v.sha + "|" + v.computed_at;
    if (v.data && key !== S.shown) { S.shown = key; S.coverage = null; S.version = { sha: v.sha, computed_at: v.computed_at }; S.data = v.data;
      const state = S.back;
      if (state?.sha === v.sha) {
        S.filter = state.filter;
        S.kinds = new Set(state.kinds);
      }
      draw();
      if (state?.sha === v.sha) {
        const open = new Set(state.open), groups = new Set(state.groups);
        // Render open graphs before restoring scroll, including positions deep in a long graph.
        for (const row of S.apps.querySelectorAll(".mv-ep")) {
          if (open.has(row._key)) { row.open = true; row.drawDetail(); }
        }
        for (const app of S.apps.querySelectorAll(".mv-app")) app.open = groups.has(app.dataset.app);
        L.desktop.restored();
      } else focus();
      S.back = null;
    }
  }
  function params() { L.setParams("map", { repo: S.p.repo, branch: S.p.branch, working: L.desktop && !S.p.branch ? "1" : null, q: S.q }); }
  function seed() {
    if (!S.data || !(S.data.seed || []).length) { S.status.textContent = "Map a repo first: this downloads its starter rules."; return; }
    const a = el("a", { href: URL.createObjectURL(new Blob([JSON.stringify(S.data.seed, null, 2)], { type: "application/json" })),
                        download: "lenscheck-invariants.seed.json" });
    a.click(); URL.revokeObjectURL(a.href);
  }

  /* ---- the map ---- */
  function draw() {
    const D = S.data, b = S.body;
    b.textContent = "";
    if (L.desktop) b.append(L.desktop.library.coverageControls(S, S.version.sha, () => { draw(); focus(); }));
    const all = D.apps.flatMap(a => a.endpoints);
    const apps = D.apps.map(a => Object.assign({}, a, { eps: a.endpoints.filter(matches) })).filter(a => a.eps.length);
    const shown = apps.reduce((n, a) => n + a.eps.length, 0);
    const kc = D.kinds || {};
    const kinds = KINDS.filter(k => kc[k]).map(k => kc[k] + " " + KIND_WORD[k]).join(" · ");
    b.append(el("p", { class: "note" }, el("b", null, String(D.total)), " entrypoints", kinds ? " (" + kinds + ")" : "",
      " · ", el("b", null, String(D.apps.length)), " apps", D.ref ? " · on " + D.ref : "",
      shown !== D.total ? " · showing " + shown : "", " · worst first",
      D.run?.type === "incremental" ? " · Incremental analysis (Beta) · reused " + D.run.reused + " of " + D.run.total :
        D.run || L.desktop ? " · Full analysis" + (D.run?.why ? " (" + D.run.why + ")" : "") : ""));
    if ((D.unread || []).length)          // files this Python could not parse: their endpoints are missing here
      b.append(el("div", { class: "callout" }, D.unread.length + " file" + (D.unread.length > 1 ? "s" : "") +
        " could not be parsed, so their endpoints are not on this map: ", el("code", null, D.unread.slice(0, 5).join(", "))));
    if ((D.ignored || []).length)         // the repo config chose these: said, never silent
      b.append(el("p", { class: "note" }, D.ignored.length + " file" + (D.ignored.length > 1 ? "s" : "") +
        " skipped by ignore_paths in .lenscheck/config.json: ", el("code", null, D.ignored.slice(0, 5).join(", ")),
        D.ignored.length > 5 ? " +" + (D.ignored.length - 5) + " more" : ""));
    // One row of filters that also count: the repo's exposure at a glance, and a click narrows the list to it.
    const counted = { "🔴": e => e.sev === "🔴", "🟠": e => e.sev === "🟠", "unauth-write": e => has(e, "open", "write"),
                      "pii-egress": e => has(e, "pii", "external"), enqueues: e => (e.enqueues || []).length > 0 };
    const filters = FILTERS.slice(0, 3).concat([["unauth-write", "Unauthenticated writes"], ["pii-egress", "PII sent out"]],
      FILTERS.slice(3));
    b.append(el("div", { class: "mv-chips", role: "group", "aria-label": "Filter" }, filters.map(([k, label]) => {
      const n = k === "all" ? all.length : all.filter(counted[k] || (e => e.tags.includes(k))).length;
      const risky = ["🔴", "🟠", "unauth-write", "pii-egress"].includes(k) && n;
      return el("button", { type: "button", class: "mv-chip" + (risky ? " risk" : ""), "data-severity": KEY[k],
        "aria-pressed": String(S.filter === k), onclick: () => setFilter(S.filter === k && k !== "all" ? "all" : k) },
        KEY[k] ? L.dot(KEY[k]) : null, label, " ", el("b", null, String(n)));
    })));
    const q = el("input", { class: "inp", type: "search", placeholder: "Search route, handler, table, host…",
                            "aria-label": "Search endpoints", value: S.q });
    q.addEventListener("input", () => { S.q = q.value; params(); drawApps(); });
    b.append(el("div", { class: "filters" }, q, el("div", { class: "mv-chips", role: "group", "aria-label": "Entrypoint kind" },
      KINDS.filter(k => kc[k]).map(k => el("button", { type: "button", class: "mv-chip", "aria-pressed": String(S.kinds.has(k)),
        onclick: () => { if (S.kinds.has(k)) S.kinds.delete(k); else S.kinds.add(k); draw(); } }, KIND_LBL[k] + " " + kc[k])))));
    S.apps = el("div");
    b.append(S.apps);
    drawApps();
  }
  function setFilter(k) { S.filter = k; draw(); }

  function drawApps() {
    const box = S.apps, D = S.data;
    box.textContent = "";
    const apps = D.apps.map(a => Object.assign({}, a, { eps: a.endpoints.filter(matches) })).filter(a => a.eps.length);
    if (!apps.length) { box.append(el("p", { class: "note" }, "No endpoints match.")); return; }
    apps.forEach(a => {
      const open = a.worst === "🔴" || a.worst === "🟠" || !!S.q.trim() || S.filter !== "all";
      box.append(el("details", { class: "mv-app", "data-app": a.app, open: open },
        el("summary", null, L.dot(KEY[a.worst]), el("b", null, a.app),
          el("span", { class: "mv-count" }, a.eps.length + (a.eps.length === 1 ? " endpoint" : " endpoints"),
            SEV.filter(s => a.counts[s]).map(s => el("span", { style: "display:inline-flex;align-items:center;gap:4px;margin-left:10px" },
              L.dot(KEY[s]), String(a.counts[s]))))),
        a.eps.map(e => endpoint(e))));
    });
  }

  function tabs() {
    const { repo, branch } = S.p, at = { repo, branch, working: !branch ? "1" : null }, n = S.items?.length || 0;
    if (!L.desktop) {
      S.tabs.replaceChildren(el("a", { href: L.hashOf("map", at), "aria-current": !S.saved && "page" }, "All endpoints"),
        el("a", { href: L.hashOf("map", { ...at, saved: "1" }), "aria-current": S.saved && "page" },
          "Saved APIs" + (n ? " (" + n + ")" : "")));
      return;
    }
    S.tabs.replaceChildren(S.saved ? el("a", { href: L.hashOf("map", at) }, "Back to all endpoints") :
      n ? el("a", { href: L.hashOf("map", { ...at, saved: "1" }) }, n + (n === 1 ? " saved API" : " saved APIs") + " in this repository") : "");
  }

  async function loadBookmarks(action = "list", extra = {}, button) {
    const mine = S, repo = S.p.repo, seq = ++S.seq;
    if (button) button.disabled = true;
    if (action === "list") S.items = null;
    tabs();
    try {
      const result = await LCJobs.request("api/bookmarks", { method: "POST",
        headers: { "Content-Type": "application/json", "X-Lenscheck": "1" },
        body: JSON.stringify({ action, repo, ...extra }) });
      if (S !== mine || S.seq !== seq) return;
      S.items = result.items;
      S.recovery = result.recovery || "";
      tabs();
      if (S.saved) drawSaved();
      else S.body.querySelectorAll("[data-pin]").forEach(b => b.update());
    } catch (err) {
      if (S === mine && S.seq === seq) S.status.textContent = err.message;
    } finally { if (button) button.disabled = false; }
  }

  function pin(e) {
    const b = el("button", { type: "button", class: "btn", "data-pin": "" });
    b.update = () => {
      const old = S.items?.find(i => i.branch === S.p.branch && i.endpoint.route === e.route &&
        i.endpoint.handler === e.handler && JSON.stringify(i.endpoint.methods) === JSON.stringify(e.methods));
      const current = old && old.sha === S.version.sha && old.computed_at === S.version.computed_at;
      b.title = current ? "Open this snapshot without analyzing again" : old ? "Pin this map as a new version. Earlier versions stay." : "Keep a local copy of this graph";
      b.textContent = current ? "View saved API" : old ? "Save version" : "Bookmark API";
      b.onclick = () => {
        if (current) location.hash = L.hashOf("map", { repo: S.p.repo, branch: S.p.branch, working: !S.p.branch ? "1" : null, saved: "1", id: old.id });
        else loadBookmarks("save", { ...S.version, branch: S.p.branch, route: e.route,
          handler: e.handler, methods: e.methods }, b);
      };
    };
    b.update();
    return b;
  }

  async function compare(item, before, after, box) {
    const mine = S, repo = S.p.repo;
    try {
      const result = await LCJobs.request("api/bookmarks", { method: "POST",
        headers: { "Content-Type": "application/json", "X-Lenscheck": "1" },
        body: JSON.stringify({ action: "compare", repo, id: item.id, before, after }) });
      if (S !== mine) return;
      box.dataset.before = before;
      box.dataset.after = after;
      const kids = [el("p", { class: "note" }, "Before: " + L.localTime(result.before.computed_at) + " · " +
        L.shortSha(result.before.sha) + " → After: " + L.localTime(result.after.computed_at) + " · " +
        L.shortSha(result.after.sha))];
      const flags = result.flags || {};
      if (L.desktop?.assistance() && result.changes.length && !flags.incomplete)
        kids.push(el("button", { class: "btn", "data-assist": "comparison", onclick: () =>
          window.previewExplanation({ kind: "comparison", repo, branch: item.branch, id: item.id,
            before, after, sha: result.after.sha }) }, "Ask about this change"));
      [
        ["analyzer_changed", "Different analyzer versions: some changes may come from the analyzer, not the code."],
        ["analyzer_unknown", "Analyzer version unknown for one side."],
        ["branch_changed", "These versions were taken on different branches."],
        ["incomplete", "One side came from an incomplete map: a missing fact is not proof it was removed."]
      ].forEach(([key, text]) => { if (flags[key]) kids.push(el("div", { class: "callout" }, text)); });
      if (result.same) kids.push(el("p", { class: "note" }, "No observed behavior change between these versions."));
      const only = g => {
        const edges = g.edges.filter(e => (e.state || "same") !== "same");
        const keep = new Set(edges.flatMap(e => [e.from, e.to]));
        const nodes = g.nodes.filter(n => (n.state || "same") !== "same" || keep.has(n.id));
        return { nodes, edges };
      };
      const g = el("div", { class: "mv-graph" });
      const checkbox = el("input", { type: "checkbox", "data-changes-only": "" });
      checkbox.checked = !!S.changesOnly;
      let zoomer = null, picked = null;
      const mark = () => {
        g.querySelectorAll("[data-id],[data-from]").forEach(n => {
          const on = n.hasAttribute("data-id")
            ? !!picked && picked.includes(n.getAttribute("data-id"))
            : !!picked && picked.includes(n.getAttribute("data-from")) && picked.includes(n.getAttribute("data-to"));
          n.classList.toggle("lc-hl", on);
        });
      };
      const overlay = el("button", { type: "button", "aria-pressed": String(!S.side),
        onclick: () => { S.side = false; paint(); } }, "Overlay");
      const side = el("button", { type: "button", "data-side": "", "aria-pressed": String(!!S.side),
        onclick: () => { S.side = true; paint(); } }, "Side by side");
      const paint = () => {
        const graph = checkbox.checked ? only(result.graph) : result.graph;
        overlay.setAttribute("aria-pressed", String(!S.side));
        side.setAttribute("aria-pressed", String(!!S.side));
        g.textContent = "";
        if (!graph.nodes.length) { g.append(el("p", { class: "note" }, "No changed nodes.")); zoomer = null; mark(); return; }
        const svg = LCGraph.draw(graph);
        g.classList.toggle("mv-side", !!S.side);
        if (S.side) {
          [["mv-before", "Before · ", result.before.computed_at], ["mv-after", "After · ", result.after.computed_at]]
            .forEach(([cls, lbl, at]) => {
              const pane = el("div", { class: cls }, el("p", { class: "note" }, lbl + L.localTime(at)));
              pane.insertAdjacentHTML("beforeend", svg);
              g.append(pane);
            });
        } else g.innerHTML = svg;
        g.querySelectorAll("[data-loc]").forEach(n => {
          n.removeAttribute("onclick");
          n.style.cursor = "default";
        });
        const state = S.back?.pairs?.[item.id];
        zoomer = LCGraph.zoom([...g.querySelectorAll("svg")], { viewBox:
          state?.before === before && state?.after === after ? state.viewBox : null });
        mark();
      };
      checkbox.addEventListener("change", () => { S.changesOnly = checkbox.checked; paint(); });
      paint();
      const toggle = el("div", { class: "seg", role: "group", "aria-label": "Graph view" }, overlay, side);
      const zoomButtons = el("div", { class: "ws-actions" },
        el("button", { type: "button", class: "btn ghost", "data-zoom": "in", onclick: () => zoomer && zoomer.zoomIn() }, "Zoom in"),
        el("button", { type: "button", class: "btn ghost", "data-zoom": "out", onclick: () => zoomer && zoomer.zoomOut() }, "Zoom out"),
        el("button", { type: "button", class: "btn ghost", "data-zoom": "reset", onclick: () => zoomer && zoomer.reset() }, "Reset zoom"));
      const changeButtons = [];
      const changes = result.changes.map(c => {
        const body = [el("b", null, c.change === "added" ? "+ added" : "− removed"), " ",
          c.category, ": ", el("code", null, c.label),
          c.loc ? el("span", { class: "mv-loc" }, " " + c.loc) : null];
        if (!c.ids || !c.ids.length) return el("li", { class: "mv-fact" }, body);
        const btn = el("button", { type: "button", "data-ids": JSON.stringify(c.ids),
          "aria-pressed": "false" }, body);
        btn.addEventListener("click", () => {
          picked = btn.getAttribute("aria-pressed") === "true" ? null : c.ids;
          changeButtons.forEach(b => b.setAttribute("aria-pressed", String(b === btn && !!picked)));
          mark();
        });
        changeButtons.push(btn);
        return el("li", { class: "mv-fact" }, btn);
      });
      kids.push(toggle, zoomButtons, g, el("label", { class: "note" }, checkbox, " Changes only"));
      kids.push(el("ul", { class: "mv-changes", "aria-label": "Changes" }, changes));
      box.replaceChildren(...kids);
      if (S.back?.pairs?.[item.id]) {
        delete S.back.pairs[item.id];
        L.desktop.restored();
      }
    } catch (err) {
      if (S === mine) S.status.textContent = err.message;
    }
  }

  function drawSaved() {
    S.body.replaceChildren();
    S.status.textContent = S.items.length ? "Every saved version stays on this computer. Opening, comparing and reviewing run no analysis."
      : "No saved APIs yet. Back on all endpoints, expand an HTTP endpoint and choose Bookmark API.";
    if (S.recovery) S.body.append(el("div", { class: "callout" }, S.recovery));
    const size = b => b < 1048576 ? Math.max(1, Math.round(b / 1024)) + " KB" : (b / 1048576).toFixed(1) + " MB";
    if (S.items.length && !S.recovery) {
      const mine = S, line = el("p", { class: "note", "data-storage": "" });
      S.body.append(line);
      LCJobs.request("api/bookmarks", { method: "POST",
        headers: { "Content-Type": "application/json", "X-Lenscheck": "1" },
        body: JSON.stringify({ action: "storage", repo: S.p.repo }) }).then(d => {
        if (S !== mine || !d.storage) return;
        const st = d.storage, n = st.versions;
        line.textContent = "History: " + n + (n === 1 ? " version" : " versions") + " · " + size(st.bytes) + " ";
        const clean = el("button", { type: "button", class: "btn ghost", "data-cleanup": "" }, "Clean up");
        if (!st.prunable) { clean.disabled = true; clean.title = "Nothing to clean up"; }
        let shown = false;
        clean.addEventListener("click", () => {
          if (shown) return;
          shown = true;
          const p = st.prunable;
          const ok = el("button", { type: "button", class: "btn", "data-cleanup-confirm": "" }, "Confirm");
          const cancel = el("button", { type: "button", class: "btn ghost" }, "Cancel");
          const preview = el("div", { class: "callout" },
            "Removes " + p + " old automatic version" + (p === 1 ? "" : "s") + " (~" + size(st.prunable_bytes) +
            "). Saved, baseline, reviewed, latest and note-linked versions stay.",
            el("div", { class: "ws-actions", style: "margin-top:8px" }, ok, cancel));
          ok.addEventListener("click", () => loadBookmarks("cleanup", {}, ok));
          cancel.addEventListener("click", () => { preview.remove(); shown = false; });
          line.after(preview);
        });
        line.append(clean);
      }).catch(() => {});
    }
    const pending = [];
    if (S.id && !S.items.some(x => x.id === S.id)) {
      S.status.textContent = "Saved API missing in this checkout. It may have been removed.";
      return;
    }
    for (const item of S.items) {
      const e = item.endpoint, row = endpoint(e, true);
      row.dataset.bookmark = item.id;
      row.querySelector("summary").append(el("span", { class: "note" }, item.branch || "Working tree",
        " · ", L.localTime(item.computed_at), " · ", L.shortSha(item.sha), " · ", item.status),
        el("span", { class: "chip" + (item.state === "changed" || item.state === "not_observed" ? " acc" : ""),
          "data-state": item.state }, STATE[item.state]),
        el("span", { class: "note" }, (item.reason ? " · " + item.reason : "") +
          (item.route && item.route !== e.route ? " · now at " + item.route : "") +
          (item.stale && item.state !== "map_needed" ? " · the map is older than the code" : "")));
      if (!S.recovery) {
        const remove = el("button", { type: "button", class: "btn ghost", onclick: () => {
          if (confirm("Remove the saved API for " + e.route + " and its " + item.versions.length +
            " saved version(s)? This cannot be undone.")) loadBookmarks("remove", { id: item.id }, remove);
        } }, "Remove bookmark");
        const watch = el("button", { type: "button", class: "btn", "data-watch": "",
          "aria-pressed": String(item.watch),
          onclick: () => loadBookmarks("watch", { id: item.id, on: !item.watch }, watch) },
          item.watch ? "Stop watching" : "Watch changes");
        row.append(el("div", { class: "ws-actions", style: "padding:8px 16px" },
          el("a", { class: "btn", href: L.hashOf("map", { repo: S.p.repo, branch: item.branch, working: !item.branch ? "1" : null, q: e.route }) },
            "Open latest map"), watch, el("button", { class: "btn", onclick: () =>
              L.desktop.library.editNote({ repo: item.repo, title: item.route, branch: item.branch || "",
                sha: item.sha, ref: item.id, evidence: String(item.baseline_id), kind: "snapshot" }) }, "Add note"), remove));

        const history = el("div", { class: "mv-history", style: "padding:0 16px 8px" });
        const box = el("div", { class: "mv-compare" });
        if (item.state === "branch_switched" && !S.recovery) {
          const across = el("button", { type: "button", class: "btn", "data-across": "",
            onclick: () => compare(item, Number(item.reviewed_id), Number(item.latest_id), box) }, "Compare across branches");
          const rebase = el("button", { type: "button", class: "btn", "data-rebase": "",
            onclick: async () => {
              await loadBookmarks("baseline", { id: item.id, obs: item.latest_id }, rebase);
              await loadBookmarks("review", { id: item.id, obs: item.latest_id });
            } }, "Start a separate baseline");
          history.append(el("div", { class: "callout" },
            item.reason || "Taken on a different branch than your last review.", el("div", null, across, " ", rebase)));
        }
        const suggestions = item.suggestions || [];
        if (item.state === "not_observed" && suggestions.length && !S.recovery) {
          const callout = el("div", { class: "callout" }, "Possibly moved. Relink to keep one history:");
          suggestions.forEach(s => {
            const link = el("button", { type: "button", class: "btn", "data-relink": "",
              onclick: () => {
                if (confirm("Join the saved history of " + item.route + " with " + s.route + "? Earlier versions stay."))
                  loadBookmarks("relink", { id: item.id, route: s.route, handler: s.handler, methods: s.methods }, link);
              } }, "Relink");
            callout.append(el("div", null, el("code", null, s.route), " · " + s.handler, " ", link));
          });
          history.append(callout);
        }
        const versions = item.versions || [];
        const option = v => el("option", { value: String(v.id) },
          L.localTime(v.computed_at) + (v.checked_out ? " · " + v.checked_out : "") +
          (v.commit ? " · " + L.shortSha(v.commit) : "") + " · " + L.shortSha(v.sha) +
          (v.id === item.baseline_id ? " · baseline" : "") +
          (v.id === item.reviewed_id ? " · reviewed" : "") +
          (v.id === item.latest_id ? " · latest" : "") +
          (v.complete ? "" : " · incomplete"));
        const beforeSel = el("select", { class: "inp" }, versions.map(option));
        const afterSel = el("select", { class: "inp" }, versions.map(option));
        if (versions.length) {
          beforeSel.value = String(item.reviewed_id ?? versions[versions.length - 1].id);
          afterSel.value = String(item.latest_id ?? versions[0].id);
        }
        const one = versions.length === 1;
        if (one) { beforeSel.disabled = true; afterSel.disabled = true; }
        const pair = (bId, aId) => {
          beforeSel.value = String(bId);
          afterSel.value = String(aId);
          checkVersion();
          compare(item, Number(beforeSel.value), Number(afterSel.value), box);
        };
        const since = el("button", { type: "button", class: "btn", disabled: one,
          onclick: () => pair(item.reviewed_id, item.latest_id) }, "Since last review");
        const against = el("button", { type: "button", class: "btn", disabled: one,
          onclick: () => pair(item.baseline_id, item.latest_id) }, "Against baseline");
        const cmp = el("button", { type: "button", class: "btn", "data-compare": "",
          onclick: () => compare(item, Number(beforeSel.value), Number(afterSel.value), box) }, "Compare");
        const review = el("button", { type: "button", class: "btn", "data-review": "",
          onclick: () => loadBookmarks("review", { id: item.id, obs: Number(afterSel.value) }, review) }, "Mark reviewed");
        const baseline = el("button", { type: "button", class: "btn", "data-baseline": "",
          onclick: () => loadBookmarks("baseline", { id: item.id, obs: Number(afterSel.value) }, baseline) }, "Set as baseline");
        function checkVersion() {
          const selected = versions.find(v => v.id === Number(afterSel.value));
          review.disabled = baseline.disabled = !selected?.complete;
        }
        afterSel.addEventListener("change", checkVersion);
        checkVersion();
        history.append(el("div", { class: "ws-actions" }, el("label", null, "Before ", beforeSel),
          el("label", null, "After ", afterSel)),
          el("div", { class: "ws-actions", style: "margin-top:8px" }, since, against, cmp, review, baseline), box);
        if (one) history.append(el("p", { class: "note" },
          "One version so far. The next map of this branch adds another automatically."));
        row.append(history);
        const last = S.back?.pairs?.[item.id];
        if (last && [last.before, last.after].every(id => versions.some(v => v.id === id)))
          pending.push(() => pair(last.before, last.after));
        else if (S.compare && S.id === item.id && ["changed", "no_change"].includes(item.state))
          pending.push(() => compare(item, Number(item.reviewed_id), Number(item.latest_id), box));
      }
      S.body.append(row);
      row.open = S.back ? S.back.open.includes(item.id) : S.id === item.id || S.items.length === 1;
      if (S.id === item.id) row.scrollIntoView({ block: "nearest" });
    }
    pending.forEach(show => show());
    if (S.back) L.desktop.restored();
  }

  function endpoint(e, snapshot = false) {
    const http = kindOf(e) === "http";
    const d = el("details", { class: "mv-ep" },
      el("summary", null, el("span", { title: L.SEV[KEY[e.sev]].l, style: "display:inline-flex" }, L.dot(KEY[e.sev])),
        el("code", null, e.route),
        el("span", { class: "mv-auth" }, http ? e.auth : "↻ " + (e.methods || []).join(", ")),
        el("span", { class: "mv-tags" }, e.tags.map(t => el("span", { class: "mv-tag" + (RISKY.includes(t) ? " risk" : "") }, t)))));
    if (!snapshot && S.coverage) d.querySelector("summary").append(L.desktop.library.coverage(S.coverage, e));
    d.drawDetail = () => {
      if (!d.isConnected || !d.open || d.dataset.drawn) return;
      d.dataset.drawn = "1";
      d.append(detail(e, snapshot));
    };
    d.addEventListener("toggle", d.drawDetail);
    d._key = JSON.stringify([e.route, e.handler, e.loc]);
    d._route = e.route;
    return d;
  }

  function detail(e, snapshot) {
    const box = el("div", { class: "mv-detail" });
    if (S.coverage && !snapshot) box.append(L.desktop.library.coverage(S.coverage, e, true));
    if (L.desktop && !snapshot) box.append(el("div", { class: "ws-actions" },
      kindOf(e) === "http" ? pin(e) : null, el("button", { class: "btn", onclick: () =>
        L.desktop.library.editNote({ repo: S.p.repo, title: e.route || e.handler, kind: "endpoint",
          route: e.route || "", handler: e.handler, loc: e.loc, methods: e.methods, branch: S.p.branch, sha: S.version.sha }) }, "Add note")));
    if (e.sev === "🔴" || e.sev === "🟠") box.append(el("div", { class: "mv-why" }, L.sevBadge(KEY[e.sev]), " ", e.why || ""));
    if ((e.enqueues || []).length) box.append(el("h4", null, "Enqueues (async)"), el("div", null, e.enqueues.map(x =>
      el("div", { class: "mv-fact" }, el("span", { class: "mv-loc" }, "async"), "enqueues ", el("b", null, x.task),
        x.writes.length ? " → writes " + x.writes.join(", ") : ""))));
    const graph = el("div", { class: "mv-graph" });
    graph.innerHTML = LCGraph.draw(e.graph);               // every label is escaped by graph.js
    if (snapshot) graph.querySelectorAll("[data-loc]").forEach(n => {
      n.removeAttribute("onclick");
      n.style.cursor = "default";
    });
    box.append(graph);
    const facts = e.graph.nodes.filter(n => n.loc);
    box.append(el("h4", null, "Where to look"), el("div", null,     // el() flattens the lists, append() would not
      facts.length ? facts.map(n => el(snapshot ? "div" : "button", snapshot ? { class: "mv-fact" } : { type: "button", class: "mv-fact clk", onclick: ev => source(n.loc, ev.currentTarget) },
        el("span", { class: "mv-loc" }, n.loc), n.label + " ", el("span", { class: "note" }, n.kind || n.type)))
        : el("div", { class: "mv-fact note" }, "—"),
      (e.unknowns || []).map(u => el("div", { class: "mv-fact mv-unk" }, "unresolved: " + u)),
      !snapshot && L.drillBtns({ repo: S.p.repo, branch: S.p.branch, route: e.route }, ["trace"])));
    return box;
  }

  /* a fact or graph node: its source, at the exact commit that was analyzed */
  function source(loc, node) {
    const det = node.closest(".mv-detail");
    if (!det) return;
    let box = det.querySelector(".mv-snippet");
    if (!box) { box = el("div", { class: "mv-snippet" }); det.append(box); }
    const i = loc.lastIndexOf(":"), file = i > 0 ? loc.slice(0, i) : loc, line = i > 0 ? (+loc.slice(i + 1) || 1) : 1;
    box.textContent = "";
    box.append(el("div", { class: "mv-snhead" }, file + ":" + line + " · loading…"));
    LCJobs.request("api/source?repo=" + encodeURIComponent(S.p.repo) + "&ref=" + encodeURIComponent(S.data.sha || "HEAD") +
      "&path=" + encodeURIComponent(file) + "&line=" + line).then(d => {
      if (!box.isConnected) return;
      box.textContent = "";
      if (!d.found) { box.append(L.noSource(file, line, S.data.sha, refresh)); box.scrollIntoView({ block: "nearest" }); return; }
      box.append(el("div", { class: "mv-snhead" }, file + ":" + line + " @ " + L.shortSha(S.data.sha)),
        el("div", { class: "mv-sncode" }, d.lines.map((ln, k) => el("div", { class: "mv-snline" + (d.start + k === d.line ? " hl" : "") },
          el("span", { class: "mv-snn" }, String(d.start + k)), el("span", null, ln || " ")))));
      box.scrollIntoView({ block: "nearest" });
    }).catch(err => { box.textContent = ""; box.append(el("div", { class: "mv-snhead" }, file + ":" + line + " — " + err.message)); });
  }

  /* a drill-down names one route: open it */
  function focus() {
    if (!S.q) return;
    const hit = [...S.apps.querySelectorAll("details.mv-ep")].filter(d => d._route === S.q.trim());
    if (hit.length !== 1) return;
    hit[0].open = true;
    hit[0].scrollIntoView({ block: "center" });
  }

  /* ---- mount / unmount ---- */
  function mount(host, p) {
    unmount();
    S = { p: { repo: p.repo || L.defaultRepo, branch: p.branch || "" }, q: p.q || "", filter: "all", kinds: new Set(KINDS),
          stop: null, data: null, shown: null, refs: null, changesOnly: false, side: false };
    host.textContent = "";
    S.pick = el("div", { class: "ip-pick", role: "group", "aria-label": "Repository and branch" });
    S.status = el("p", { class: "note", role: "status", "aria-live": "polite" });
    S.body = el("div");
    host.append(S.pick, S.status, S.body);
    if (L.desktop) {
      S.saved = p.saved === "1";
      const state = L.desktop.previous();
      if (state && state.repo === S.p.repo && state.branch === S.p.branch && S.saved === state.saved) {
        S.back = state;
        S.side = state.side;
        S.changesOnly = state.changesOnly;
      }
      S.seq = 0;
      S.id = p.id;
      S.compare = p.compare === "1";
      S.tabs = el("div", { class: L.desktop ? "mv-saved-line" : "ws-tabs" });
      const repos = L.desktop.repoTabs(S.p.repo, S.saved);
      host.prepend(S.tabs);
      if (repos) host.prepend(repos);
      if (S.saved) {
        S.pick.hidden = true;
        S.status.textContent = "Loading saved APIs…";
        LCGraph.onNode = null;
        loadBookmarks();
        return;
      }
    }
    LCGraph.onNode = (loc, node) => source(loc, node);
    const mine = S;
    L.repos().then(() => { if (S === mine && !S.p.repo && L.defaultRepo) { S.p.repo = L.defaultRepo; drawPicker(); loadRefs(); show(); } });
    drawPicker(); loadRefs(); show();
  }
  function unmount() { stop(); S = null; }

  window.LCViews = window.LCViews || {};
  function capture() {
    if (!S) return null;
    if (!S.saved && !S.data && S.back) return S.back;
    const open = [...S.body.querySelectorAll(".mv-ep[open]")].map(d => d.dataset.bookmark || d._key);
    const pairs = {};
    for (const box of S.body.querySelectorAll(".mv-compare[data-before]")) {
      pairs[box.closest("[data-bookmark]").dataset.bookmark] = { before: Number(box.dataset.before),
        after: Number(box.dataset.after), viewBox: box.querySelector("svg")?.getAttribute("viewBox").split(" ").map(Number) };
    }
    const groups = [...S.body.querySelectorAll(".mv-app[open]")].map(d => d.dataset.app);
    return { repo: S.p.repo, branch: S.p.branch, q: S.q, groups, saved: S.saved, sha: S.version?.sha, kinds: [...S.kinds], filter: S.filter, open,
      pairs, side: S.side, changesOnly: S.changesOnly };
  }
  window.LCViews.map = { mount, unmount, capture };
})();
