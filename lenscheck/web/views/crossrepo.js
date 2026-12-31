/* Cross-repo: which tables several repos share (who writes, who reads), and the API calls and Celery tasks
   between them. State only: how a change reaches other repos lives in the Impact report.

   State lives in the URL: #crossrepo?repos=o/a@dev,o/b&route=orders/&table=Order&writes=1. A drill-down names
   the route (or table) it came from, and the view opens on the tables that route touches.
   Mounted by dashboard.html, which provides window.LC. */
(function () {
  "use strict";
  const L = window.LC, el = L.el;
  const BADGE = { multi_writer: ["crit", "Multi-writer"], producer_consumer: ["high", "Producer → consumer"], read_only: ["", "Read-only"] };
  const ENT = [["http", "HTTP"], ["task", "Task"], ["command", "Command"], ["signal", "Signal"]];
  const SHOW = 6;              // endpoints listed per repo and side before "+n more"
  let S = null;

  const entOf = route => { const m = /^(task|command|signal):/.exec(route || ""); return m ? m[1] : "http"; };
  const short = name => String(name || "").replace(/@([0-9a-f]{7})[0-9a-f]{5,}$/, "@$1");
  const selection = (repo, branch = "") => L.desktop ? { repo, branch } : repo + (branch ? "@" + branch : "");
  const split = item => {
    if (typeof item === "object") return [item.repo, item.branch];
    if (L.desktop?.openRepos().includes(item) || /^(git@|https?:|ssh:)/.test(item)) return [item, ""];
    const i = item.lastIndexOf("@");
    return i < 0 ? [item, ""] : [item.slice(0, i), item.slice(i + 1)];
  };
  function selections(value) {
    if (L.desktop && value.startsWith("[")) {
      try {
        const items = JSON.parse(value);
        if (Array.isArray(items) && items.every(x => typeof x?.repo === "string" && typeof x.branch === "string"))
          return items;
      } catch (_) { /* invalid link */ }
      return [];
    }
    return value.split(",").map(s => s.trim()).filter(Boolean).map(s => selection(...split(s)));
  }
  const encoded = () => L.desktop ? JSON.stringify(S.repos) : S.repos.join(",");

  /* ---- picker: several repos, a branch each ---- */
  function drawPicker() {
    const box = S.pick;
    box.textContent = "";
    S.repos.forEach((item, i) => {
      const [slug, branch] = split(item);
      const b = el("input", { class: "inp", placeholder: L.branchHint, "aria-label": "Branch of " + slug, value: branch });
      b.addEventListener("change", () => { S.repos[i] = selection(slug, b.value.trim()); show(); });
      box.append(el("span", { class: "xr-pick" }, el("span", { class: "mono" }, slug), b,
        el("button", { class: "iconbtn", type: "button", "aria-label": "Remove " + slug,
                       onclick: () => { S.repos.splice(i, 1); show(); } }, "×")));
    });
    const add = el("input", { class: "inp", list: "auRepos", placeholder: "add " + L.repoHint, "aria-label": "Add a repository",
                              autocomplete: "off" });
    const doAdd = () => {
      const v = add.value.trim();
      if (!L.repoOk(v)) { S.status.textContent = "Type a repo: " + L.repoHint; return; }
      if (!S.repos.some(r => split(r)[0] === v)) S.repos.push(selection(v));
      show();
    };
    add.addEventListener("change", doAdd);
    const wo = el("input", { type: "checkbox", checked: S.writes });
    wo.addEventListener("change", () => { S.writes = wo.checked; show(); });
    box.append(L.repoField(add), el("button", { class: "btn", type: "button", onclick: doAdd }, "Add"),
      el("label", { class: "note" }, wo, " writes only"));
    if (S.repos.length >= 2) box.append(el("button", { class: "btn", type: "button", onclick: refresh }, "Refresh"));
  }

  /* ---- loading ---- */
  const path = () => "api/crossrepo?repos=" + encodeURIComponent(encoded()) + "&writes_only=" + (S.writes ? "1" : "0");
  function stop() { if (S && S.stop) { S.stop(); S.stop = null; } }
  function params() {
    L.setParams("crossrepo", { repos: encoded(), route: S.route, table: S.table, writes: S.writes ? "1" : "" });
  }
  function show() {
    stop();
    drawPicker(); params();
    S.body.textContent = ""; S.shown = null;
    if (S.repos.length < 2) { S.status.textContent = "Add at least two repos to see what they share."; return; }
    S.status.textContent = "Loading the saved result…";
    S.stop = LCJobs.show(path(), onView, e => { if (S) S.status.textContent = "Error: " + e.message; });
  }
  function refresh() {
    stop();
    const mine = S;
    LCJobs.refresh({ kind: "crossrepo", repos: S.repos, writes_only: S.writes }, path(), onView,
      e => { if (S) S.status.textContent = "Error: " + e.message; })
      .then(s => { if (typeof s !== "function") return; if (S === mine) S.stop = s; else s(); });
  }
  function onView(v) {
    if (!S) return;
    S.status.textContent = LCJobs.note(v);
    const key = v.sha + "|" + v.computed_at;
    if (v.data && key !== S.shown) { S.shown = key; S.data = v.data; draw(); }
  }

  /* ---- the result ---- */
  function touches(t) {         // does the drilled-into route (else table) touch this shared table?
    if (S.route) return Object.values(t.by_repo).some(a => (a.written_by || []).concat(a.read_by || []).some(e => e.route === S.route));
    if (S.table) return t.table.toLowerCase() === S.table.toLowerCase();
    return true;
  }
  function matches(t) {
    if (!S.kinds.has(t.kind)) return false;
    if (S.ukOnly && !(t.unique_keys || []).length) return false;
    if (S.writer && !(t.writers || []).includes(S.writer)) return false;
    if (S.focus && !touches(t)) return false;
    const eps = Object.values(t.by_repo).flatMap(a => (a.written_by || []).concat(a.read_by || []));
    if (!eps.some(e => S.ents.has(entOf(e.route))) && eps.length) return false;
    const q = S.q.trim().toLowerCase();
    return !q || [t.table, t.database || ""].concat(eps.map(e => e.route + " " + e.handler + " " + e.loc)).join(" ").toLowerCase().includes(q);
  }

  // Table access is a relation to a data store. It does not imply an API call between services.
  function architecture(data) {
    const edges = [];
    for (const [kind, links] of [["HTTP", data.api_links], ["Task", data.task_links]]) {
      for (const l of links || []) edges.push({ from: l.from_repo, to: l.to_repo, kind,
        match: l.match === "exact" ? "Exact" : "Partial · verify",
        via: l.call || l.dispatch, evidence: [l.from.handler, l.from.dispatch_loc || l.from.loc,
          l.to.handler || l.to.task, l.to.loc || l.to.route].filter(Boolean).join(" · ") });
    }
    for (const t of data.shared_tables) {
      for (const [repo, access] of Object.entries(t.by_repo)) {
        for (const [kind, eps] of [["Writes", access?.written_by], ["Reads", access?.read_by]]) {
          if (eps?.length) edges.push({ from: repo, to: [t.database, t.table].filter(Boolean).join("."),
            kind, match: "Shared table", via: t.table,
            evidence: eps.map(e => [e.route, e.handler, e.loc].filter(Boolean).join(" ")).join(" · ") });
        }
      }
    }
    for (const entry of data.unresolved || []) edges.push({ from: entry.from_repo, kind: entry.kind,
      to: "Unresolved", via: entry.via, match: "Destination unknown", evidence: entry.loc });
    const pick = (label, values) => el("select", { class: "inp", "aria-label": label, onchange: drawLinks },
      el("option", { value: "" }, label), values.map(value => el("option", { value }, short(value))));
    const repo = pick("All services", data.repos), kind = pick("All relationships", ["HTTP", "Task", "Writes", "Reads"]);
    const graph = el("div", { class: "mv-graph" }), list = el("div");
    function drawLinks() {
      const visible = edges.filter(e => (!repo.value || [e.from, e.to].includes(repo.value)) &&
        (!kind.value || e.kind === kind.value));
      const connections = new Map();
      for (const edge of visible) {
        if (edge.match === "Destination unknown") continue;
        const key = JSON.stringify([edge.from, edge.to, edge.kind, edge.match]);
        if (!connections.has(key)) connections.set(key, { ...edge, count: 0 });
        connections.get(key).count++;
      }
      const nodes = [], lines = [], ids = new Map();
      const node = (type, value) => {
        const key = JSON.stringify([type, value]);
        if (!ids.has(key)) {
          const id = "n" + nodes.length;
          ids.set(key, id);
          nodes.push({ id, type, label: short(value) });
        }
        return ids.get(key);
      };
      const expand = new Map();
      for (const e of [...connections.values()].slice(0, 30)) {
        const toType = e.match === "Shared table" ? "table" : "cache";
        const label = e.kind + (e.match.startsWith("Partial") ? " ?" : "") + (e.count > 1 ? " ×" + e.count : "");
        // A middle node gives each relation its own row even when the endpoints coincide.
        const via = "via" + nodes.length;
        expand.set(via, e);
        nodes.push({ id: via, type: "handler", label: label + " →" });
        lines.push({ from: node("route", e.from), to: via }, { from: via, to: node(toType, e.to) });
      }
      graph.innerHTML = nodes.length ? LCGraph.draw({ nodes, edges: lines }) : "";
      graph.querySelectorAll("[data-g]").forEach(n => n.removeAttribute("data-g"));
      graph.querySelectorAll("[data-id]").forEach(n => {
        const edge = expand.get(n.dataset.id);
        if (!edge) return;
        n.setAttribute("role", "button");
        n.setAttribute("tabindex", "0");
        n.setAttribute("aria-label", "Show " + edge.kind + " evidence from " + edge.from + " to " + edge.to);
        n.style.cursor = "pointer";
        n.onclick = () => {
          let first;
          list.querySelectorAll("tbody details").forEach((details, i) => {
            const row = visible[i];
            details.open = ["from", "to", "kind", "match"].every(key => row[key] === edge[key]);
            if (details.open && !first) first = details;
          });
          first?.querySelector("summary").focus();
        };
        n.onkeydown = event => {
          if (["Enter", " "].includes(event.key)) { event.preventDefault(); n.onclick(); }
        };
      });
      const labels = ["From", "Relationship", "Target", "Evidence"];
      const table = el("table", { class: "t" }, el("thead", null, el("tr", null,
        labels.map(t => el("th", { scope: "col" }, t)))), el("tbody", null, visible.map(e =>
        el("tr", null, el("td", { title: data.checkouts?.[e.from] }, short(e.from)), el("td", null, e.kind, el("div", { class: "note" }, e.match)),
          el("td", { title: data.checkouts?.[e.to] }, short(e.to)), el("td", null, el("details", null,
            el("summary", null, e.via), el("div", { class: "lib-body" }, e.evidence)))))));
      list.replaceChildren(el("p", { class: "note", role: "status" }, visible.length + " relationships · select a relationship for evidence. " +
        "Partial matches need verification. Unresolved destinations appear only in the table." + (connections.size > 30 ? " First 30 groups drawn. Filter to narrow the graph." : "")),
        el("div", { class: "tw arch-list" }, table));
    }
    drawLinks();
    return el("section", { class: "card", "data-architecture": "" }, el("h2", null, "Service relationships"),
      el("div", { class: "lib-fields" }, repo, kind), graph, list);
  }

  function draw() {
    const D = S.data, b = S.body, sum = D.summary || {};
    b.textContent = "";
    b.append(el("p", { class: "note" }, D.repos.map(short).join(" · ") + " — " + (sum.shared_tables || 0) + " shared tables · " +
      (sum.api_links || 0) + " API calls · " + (sum.task_links || 0) + " task links"));
    if (L.desktop) b.append(architecture(D));
    if (S.route || S.table) {
      const hits = D.shared_tables.filter(touches).length;
      b.append(el("p", { class: "note" }, "Opened from ", el("code", null, S.route || S.table), ": " + hits + " shared table" +
        (hits === 1 ? "" : "s") + " touched. ",
        el("button", { class: "btn", type: "button", onclick: () => { S.focus = !S.focus; draw(); } }, S.focus ? "Show all tables" : "Only those")));
    }
    const count = k => D.shared_tables.filter(t => t.kind === k).length;
    const q = el("input", { class: "inp", type: "search", placeholder: "Search table, route, handler, file…", "aria-label": "Search tables",
                            value: S.q });
    q.addEventListener("input", () => { S.q = q.value; drawCards(); });
    const writers = [...new Set(D.shared_tables.flatMap(t => t.writers || []))].sort();
    const wsel = el("select", { "aria-label": "Written by", onchange: e => { S.writer = e.target.value; drawCards(); } },
      el("option", { value: "" }, "written by: any repo"), writers.map(w => el("option", { value: w, selected: w === S.writer }, short(w))));
    const uk = el("input", { type: "checkbox", checked: S.ukOnly });
    uk.addEventListener("change", () => { S.ukOnly = uk.checked; drawCards(); });
    b.append(el("div", { class: "filters" }, q,
      el("div", { class: "mv-chips", role: "group", "aria-label": "Kind" }, Object.keys(BADGE).map(k =>
        el("button", { type: "button", class: "mv-chip", "aria-pressed": String(S.kinds.has(k)),
          onclick: () => { if (S.kinds.has(k)) S.kinds.delete(k); else S.kinds.add(k); draw(); } },
          BADGE[k][0] ? L.dot(BADGE[k][0]) : null, BADGE[k][1] + " ", el("b", null, String(count(k)))))),
      el("label", { class: "note" }, uk, " has a unique key"), wsel,
      el("div", { class: "mv-chips", role: "group", "aria-label": "Entrypoint kind" }, ENT.map(([k, label]) =>
        el("button", { type: "button", class: "mv-chip", "aria-pressed": String(S.ents.has(k)),
          onclick: () => { if (S.ents.has(k)) S.ents.delete(k); else S.ents.add(k); draw(); } }, label)))));
    S.cards = el("div");
    b.append(S.cards);
    drawCards();
    b.append(el("div", null, links("Cross-repo API calls", D.api_links || [], l => [el("b", null, short(l.from_repo)), " ", el("code", null, l.from.handler),
      el("span", { class: "note mono" }, " " + l.from.loc), " → call ", el("code", null, (l.method ? l.method + " " : "") + l.call), " → ",
      el("b", null, short(l.to_repo)), " ", el("code", null, l.to.handler), el("span", { class: "note" }, " " + l.to.route)]),
      links("Cross-repo Celery tasks", D.task_links || [], l => [el("b", null, short(l.from_repo)), " ", el("code", null, l.from.handler),
        el("span", { class: "note mono" }, " " + (l.from.dispatch_loc || "")), " → ", el("code", null, l.dispatch), " → ",
        el("b", null, short(l.to_repo)), " task ", el("code", null, l.to.task)])));
  }

  function drawCards() {
    const box = S.cards, D = S.data;
    box.textContent = "";
    const list = D.shared_tables.filter(matches);
    if (!list.length) { box.append(el("p", { class: "note" }, D.shared_tables.length ? "No tables match." : "These repos share no table.")); return; }
    list.forEach(t => box.append(card(t, S.focus && (S.route || S.table) ? true : list.length <= 3)));
  }

  function eps(list) {
    if (!list || !list.length) return el("span", { class: "note" }, "—");
    return el("ul", { class: "xr-eps" }, list.slice(0, SHOW).map(e => el("li", { class: e.route === S.route ? "hit" : null },
      el("code", null, e.route), " ", el("span", { class: "note" }, e.handler + " · " + e.loc))),
      list.length > SHOW ? el("li", { class: "note" }, "+" + (list.length - SHOW) + " more") : null);
  }

  function cols(t) {            // for a multi-writer: the columns both write (coordinate), or "different columns"
    if (t.kind !== "multi_writer") return null;
    const shared = t.shared_write_columns || [], dist = t.distinct_write_columns || {}, comp = t.write_cols_complete || {};
    const unknown = (t.writers || []).some(r => !comp[r]);
    const caveat = unknown ? " (some writes' columns are unknown: verify)" : "";
    if (shared.length) return el("div", { class: "callout" }, "Both write ", el("code", null, shared.join(", ")), ": coordinate" + caveat);
    const per = (t.writers || []).filter(r => (dist[r] || []).length).map(r => short(r) + ": " + dist[r].slice(0, 8).join(", ")).join(" · ");
    return el("p", { class: "note" }, (unknown ? "No known shared column" + caveat : "Different columns, not a shared write") +
      (per ? ". " + per : ""));
  }

  function card(t, open) {
    const uk = (t.unique_keys || []).map(k => k.join("+")).join("; ");
    return el("details", { class: "mv-app", open: open },
      el("summary", null, el("code", null, (t.database ? t.database + "." : "") + t.table),
        el("span", { class: "sev " + BADGE[t.kind][0] }, BADGE[t.kind][1]),
        el("span", { class: "mv-count" }, "writers: " + ((t.writers || []).map(short).join(", ") || "—"))),
      el("div", { class: "mv-detail" },
        uk ? el("p", { class: "note" }, (t.kind === "multi_writer" ? "Coordinate on unique key " : "Unique key "), el("code", null, uk)) : null,
        cols(t),
        el("div", { class: "xr-repos" }, S.data.repos.map(r => {
          const a = t.by_repo[r];
          return el("div", { class: "xr-repo" }, el("b", null, short(r)), a ? [
            el("div", null, el("span", { class: "chip" }, "WRITES"), eps(a.written_by)),
            el("div", null, el("span", { class: "chip" }, "READS"), eps(a.read_by))] : el("div", { class: "note" }, "not touched"));
        }))));
  }

  function links(title, all, line) {
    if (!all.length) return null;
    const exact = all.filter(l => l.match === "exact").length;
    return el("section", { class: "card", style: "margin-top:14px" }, el("h2", null, title + " (" + all.length + ")"),
      el("p", { class: "sub" }, exact + " exact, " + (all.length - exact) + " matched on a partial name (verify)"),
      el("ul", { class: "xr-links" }, all.map(l => el("li", null,
        el("span", { class: "chip" }, l.match === "exact" ? "exact" : "tail · verify"), " ", line(l)))));
  }

  /* ---- mount / unmount ---- */
  function mount(host, p) {
    unmount();
    S = { repos: selections(p.repos || ""), route: p.route || "", table: p.table || "",
          writes: p.writes === "1", focus: !!(p.route || p.table), q: "", kinds: new Set(Object.keys(BADGE)),
          ents: new Set(ENT.map(e => e[0])), ukOnly: false, writer: "", stop: null, data: null, shown: null };
    host.textContent = "";
    S.pick = el("div", { class: "ip-pick", role: "group", "aria-label": "Repositories" });
    S.status = el("p", { class: "note", role: "status", "aria-live": "polite" });
    S.body = el("div");
    host.append(S.pick, S.status, S.body);
    L.repos();
    show();
  }
  function unmount() { stop(); S = null; }

  window.LCViews = window.LCViews || {};
  window.LCViews.crossrepo = { mount: mount, unmount: unmount };
})();
