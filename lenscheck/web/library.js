/* The desktop library opens retained evidence without requesting an analysis. */
window.createLibrary = function (L, tools) {
  "use strict";
  const { el, hashOf, shortSha, localTime } = L;
  const { api, name, button, dialog, link, update, navigate } = tools;
  async function request(action, repo, params = {}) {
    const body = { ...params, action, repo };
    try { return await api("api/library", body); }
    catch (e) {
      // A dropped connection is safe to retry once for reads only.
      if (!(e instanceof TypeError) || !["index", "list", "open_trace", "open_run", "evidence"].includes(action)) throw e;
      return api("api/library", body);
    }
  }
  const risk = { "🔴": "Critical", "🟠": "High", "🟡": "Medium", "🟢": "Low" };
  const methods = row => (row.methods || []).filter(m => /^[A-Z]+$/.test(m));
  const tabs = { saved: "Saved APIs", watching: "Saved APIs", traces: "Saved traces", notes: "Notes", runs: "Scan activity" };
  const note = message => el("p", { class: "note", role: "status" }, message);
  const error = () => el("div", { class: "ws-error", role: "alert" });
  const option = (value, label, current) => el("option", { value, selected: value === current }, label);
  const field = (label, ...options) => el("select", { class: "inp", "aria-label": label }, options);
  const meta = row => [name(row.repo), row.branch || "Working tree", shortSha(row.sha || ""), localTime(row.at)]
    .filter(Boolean).join(" · ");

  function collections(data, group) {
    const d = dialog("Collections"), message = error();
    const pick = field("Edit collection", option("", "New collection"),
      ...(data.collections || []).map(g => option(g.id, g.name, group?.id)));
    const title = el("input", { class: "inp", maxlength: 60, placeholder: "Collection name", "aria-label": "Collection name" });
    const choices = el("div", { class: "lib-members" });
    const boxes = data.repos.filter(r => r.state !== "blocked").map(r => {
      const box = el("input", { type: "checkbox", value: r.repo });
      choices.append(el("label", { title: r.repo }, box, name(r.repo)));
      return box;
    });
    async function submit(action) {
      try {
        const members = boxes.filter(b => b.checked).map(b => b.value);
        await update({ action, id: pick.value, name: title.value.trim(), members });
        d.close();
      } catch (e) { message.textContent = e.message; }
    }
    const remove = button("Delete collection", () => {
      if (confirm("Delete this collection? Your checkouts and saved items will stay.")) submit("remove_collection");
    }, "ghost");
    const copy = button("Duplicate", () => {
      pick.value = ""; title.value = (title.value + " copy").slice(0, 60);
      remove.hidden = copy.hidden = true;
      title.focus();
    });
    function show() {
      const current = data.collections?.find(g => g.id === pick.value);
      title.value = current?.name || "";
      boxes.forEach(b => { b.checked = !!current?.members.includes(b.value); });
      remove.hidden = copy.hidden = !current;
      message.textContent = "";
    }
    pick.onchange = show;
    show();
    d.body.append(note("Group open repositories. Each repository can belong to several collections."),
      el("div", { class: "lib-fields" }, pick, title), choices, message,
      el("div", { class: "acts ws-actions" }, remove, copy, button("Cancel", d.close),
        button("Save collection", () => submit("collection"), "pri")));
  }

  function editNote(row) {
    const d = dialog(row.id ? "Edit note" : "Add note"), message = error();
    const text = el("textarea", { class: "inp", rows: 6, maxlength: 4000, "aria-label": "Personal note",
      placeholder: "What do you want to remember?" }, row.body || "");
    d.body.append(note([name(row.repo), row.title, shortSha(row.sha)].join(" · ")), text, message,
      el("div", { class: "acts" }, button("Cancel", d.close), button("Save note", async () => {
        try {
          await request("note", row.repo, { ...row, text: text.value });
          d.close();
          if (row.id) navigate("library", { tab: "notes" });
        } catch (e) { message.textContent = e.message; }
      }, "pri")));
    text.focus();
  }

  function saveTrace(selection, result) {
    const message = el("span", { class: "note", role: "status" });
    const save = button("Save trace", async () => {
      save.disabled = true;
      try {
        const { id } = await request("save_trace", selection.repo, { ...selection,
          sha: result.sha, computed_at: result.computed_at });
        save.replaceWith(link("View saved trace", "library", { tab: "traces", id }));
      } catch (e) { save.disabled = false; message.textContent = e.message; }
    });
    return el("span", { class: "ws-actions", "data-save-trace": "" }, save, message);
  }

  const targets = { Endpoint: "endpoint", Finding: "finding", API: "snapshot", Trace: "trace" };
  function reference(r) {
    return { title: r.title, kind: targets[r.type], branch: r.branch || "", sha: r.sha,
      ref: r.id || "", evidence: String(r.evidence || r.baseline_id || ""), route: r.route || "",
      rule: r.rule || "", handler: r.handler || "", loc: r.loc || "" };
  }
  function relink(r, candidates) {
    const d = dialog("Relink note"), message = error();
    const filter = el("input", { class: "inp", type: "search", placeholder: "Filter evidence", "aria-label": "Filter evidence" });
    const pick = field("New evidence");
    function show() {
      const q = filter.value.trim().toLowerCase();
      pick.replaceChildren(option("", "Choose evidence…"));
      candidates.forEach((x, i) => {
        const label = [x.type, ...methods(x), x.title, x.handler, x.loc, x.rule, shortSha(x.sha)].filter(Boolean).join(" · ");
        if (label.toLowerCase().includes(q)) pick.append(option(String(i), label));
      });
    }
    filter.oninput = show;
    show();
    d.body.append(note("Keep the original reference to " + r.title + " · " + shortSha(r.sha) + "."),
      el("div", { class: "lib-fields" }, filter, pick), message, el("div", { class: "acts" }, button("Cancel", d.close),
        button("Relink", async () => {
          if (!pick.value) { message.textContent = "Select evidence from this checkout."; return; }
          try {
            await request("relink", r.repo, { id: r.id, ...reference(candidates[Number(pick.value)]) });
            d.close(); navigate("library", { tab: "notes" });
          } catch (e) { message.textContent = e.message; }
        }, "pri")));
    filter.focus();
  }

  function facts(row) {
    const title = [risk[row.sev], ...methods(row), row.route || row.handler, row.rule].filter(Boolean).join(" ");
    const box = el("details", { class: "lib-facts" }, el("summary", null, title),
      note([row.kind, row.handler, row.loc, row.auth].filter(Boolean).join(" · ")), el("p", null, row.why || ""));
    if (row.graph) box.addEventListener("toggle", () => {
      if (!box.open || box.querySelector("svg")) return;
      const graph = el("div", { class: "mv-graph", "aria-hidden": "true" });
      graph.innerHTML = LCGraph.draw({ ...row.graph, nodes: row.graph.nodes.map(n => ({ ...n, loc: "" })) });
      box.append(graph, el("ul", null, row.graph.nodes.map(n =>
        el("li", null, [n.type, n.label, n.loc, n.state].filter(Boolean).join(" · ")))));
    });
    return box;
  }

  function showArtifact(area, result) {
    if (result.trace) return LCFlow.render(area, result.trace);
    if (result.architecture) {
      const a = result.architecture;
      const entries = [...a.api_links, ...a.task_links].map(l => [l.from_repo, l.from.dispatch_loc || l.from.loc,
        l.call || l.dispatch, "→", l.to_repo, l.to.loc, l.match === "exact" ? "Exact match" : "Partial · verify"]);
      for (const t of a.shared_tables) entries.push([t.table, "Shared table", "Writers", ...t.writers, "Readers", ...t.readers]);
      for (const u of a.unresolved || []) entries.push([u.from_repo, u.loc, u.via, "Destination unresolved"]);
      area.append(note(a.repos.join(" · ")), entries.length ? el("ul", null, entries.map(parts =>
        el("li", null, parts.join(" ")))) : note("No relationships found."));
      return;
    }
    const rows = result.row ? [result.row] : result.rows;
    if (!rows.length) { area.append(note("No matching entries in this scan.")); return; }
    if (result.incomplete) area.append(note("Incomplete analysis. Some evidence may be missing."));
    const list = el("div");
    let cursor = 0;
    const more = button("Show more", append);
    function append() {
      const page = rows.slice(cursor, cursor + 50);
      cursor += page.length;
      list.append(...page.map(facts));
      more.hidden = cursor >= rows.length;
    }
    area.append(list, more);
    append();
    if (rows.length === 1) list.firstChild.open = true;
  }

  // Coverage JSON never leaves the browser. Bind each overlay to this map and its exact revision.
  function coverageControls(S, sha, redraw) {
    const file = el("input", { type: "file", accept: ".json", "aria-label": "Coverage JSON" });
    const revision = el("input", { class: "inp", placeholder: "Coverage revision", "aria-label": "Coverage revision" });
    const status = el("p", { class: "note", role: "status" });
    const details = el("details", { class: "card mv-coverage", open: !!S.coverage },
      el("summary", null, "Test coverage" + (S.coverage ? " · " + S.coverage.name : "")),
      el("p", { class: "note" }, "Import coverage.py JSON for revision ", el("code", null, sha),
        ". Supply the revision that produced the report. Executed lines do not establish that authorization or side effects were asserted."),
      el("div", { class: "lib-fields" }, file, revision,
        el("button", { class: "btn", onclick: apply }, "Apply coverage"),
        S.coverage ? el("button", { class: "btn", onclick: () => { S.coverage = null; redraw(); } }, "Clear") : null), status);
    async function apply() {
      const selected = file.files[0];
      if (!selected || selected.size > 25000000) { status.textContent = "Select a JSON file up to 25 MB."; return; }
      try {
        const raw = JSON.parse(await selected.text());
        if (!details.isConnected) return;
        const ref = raw.meta?.revision || revision.value.trim();
        if (typeof ref !== "string") throw new Error();
        const files = new Map();
        if (!raw.files || Array.isArray(raw.files) || typeof raw.files !== "object") throw new Error();
        for (const [path, data] of Object.entries(raw.files)) {
          if (!Array.isArray(data.executed_lines) || !Array.isArray(data.missing_lines)) throw new Error();
          const rel = path.startsWith(S.p.repo + "/") ? path.slice(S.p.repo.length + 1) : path.replace(/^\.\//, "");
          const hit = new Set(data.executed_lines), miss = new Set(data.missing_lines);
          if (files.has(rel) || [...hit, ...miss].some(n => !Number.isSafeInteger(n) || n < 1 || (hit.has(n) && miss.has(n)))) throw new Error();
          files.set(rel, { hit, miss });
        }
        S.coverage = { files, name: selected.name, ref, sha };
        redraw();
      } catch (_) { status.textContent = "Invalid coverage.py JSON report."; }
    }
    if (S.coverage) status.textContent = !S.coverage.ref ? "Unknown revision. Supply the report revision to see measurements." :
      S.coverage.ref !== sha ? "Outdated report. Its revision differs from this revision." :
        "Showing measured evidence lines for " + sha + " · " + S.coverage.files.size + " files";
    return details;
  }

  function coverage(overlay, row, detail = false) {
    const { files, ref, sha } = overlay;
    const locations = new Map();
    if (row.loc) locations.set(row.loc, "Handler");
    for (const n of row.graph?.nodes || []) {
      if (n.loc && n.state !== "removed") locations.set(n.loc, n.type === "handler" ? "Handler" : n.label);
    }
    let hit = 0, miss = 0, unknown = 0;
    const lines = [];
    if (ref === sha) for (const [loc, label] of locations) {
      const i = loc.lastIndexOf(":"), file = files.get(loc.slice(0, i)), line = Number(loc.slice(i + 1));
      let state;
      if (file?.hit.has(line)) { hit++; state = "Covered"; }
      else if (file?.miss.has(line)) { miss++; state = "Uncovered"; }
      else { unknown++; state = "Unknown"; }
      if (detail) lines.push(el("li", null, label, " · ", loc, " · ", state));
    }
    const status = !hit ? "Uncovered" : miss || unknown ? "Partial" : "Covered";
    const label = ref && ref !== sha ? "Coverage outdated" : !hit && !miss ? "Coverage unknown" :
      status + " · " + hit + "/" + (hit + miss) + " measured" + (unknown ? " · " + unknown + " unknown" : "");
    if (detail) return el("div", { class: "lib-body" }, label, lines.length ? el("ul", null, lines) : null);
    return el("span", { class: "chip", "data-coverage": "" }, label);
  }

  const remembered = new Map();
  async function render(host, repos, p, search) {
    const tab = Object.hasOwn(tabs, p.tab) ? p.tab : "saved";
    const memoryKey = search ? "search" : tab;
    // Restore filters when returning from evidence, without storing note text in the URL.
    p = { ...remembered.get(memoryKey), ...p };
    const title = el("h1", null, search ? "Search results" : tabs[tab]);
    const head = el("div", { class: "head" }, el("div", null, title,
      note(search ? "Endpoints, findings, tables and saved items across the repositories in scope." :
        tab === "runs" ? "Scans run on this computer, newest first. Opening a result runs no analysis." :
          "Kept on this computer. Opening a saved item runs no analysis.")));
    const status = note("Loading…"), area = el("div", { class: "card" });
    host.replaceChildren(head);
    // Saved things share one strip; a watched API is a saved API with a filter, and scan activity has its own page.
    if (!search && tab !== "runs") {
      const here = tab === "watching" ? "saved" : tab;
      host.append(el("nav", { class: "ws-tabs lib-tabs", "aria-label": "Saved" },
        ["saved", "traces", "notes"].map(key => el("a", { href: hashOf("library", { tab: key }),
          "aria-current": key === here ? "page" : null }, tabs[key]))));
      if (here === "saved") host.append(el("div", { class: "seg lib-show", role: "group", "aria-label": "Show" },
        [["saved", "All"], ["watching", "Watched"]].map(([key, text]) => el("button", { type: "button",
          "aria-pressed": String(key === tab), onclick: () => { location.hash = hashOf("library", { tab: key }); } }, text))));
    }
    host.append(status, area);
    if (!repos.length) { status.textContent = "Choose a repository or collection with open checkouts."; return; }
    if (p.evidence) {
      const r = repos.find(x => x.repo === p.repo);
      if (!r) { status.textContent = "Evidence unavailable in this scope."; return; }
      status.textContent = meta(p) + " · Read-only evidence";
      try {
        const result = await request("evidence", r.repo, { kind: p.kind, branch: p.branch, evidence: p.evidence,
          ref: p.ref, sha: p.sha });
        if (area.isConnected) showArtifact(area, result);
      } catch (e) { status.textContent = e.message; }
      return;
    }
    const rows = [], missing = [], errors = [];
    // Bound concurrent reads on large workspaces.
    const pending = repos.slice();
    async function load() {
      while (pending.length && status.isConnected) {
        const r = pending.shift(), repo = r.repo;
        const add = (type, data) => rows.push({ ...data, type, repo });
        try {
          for (const b of r.bookmarks || []) add("API", { ...b, title: b.route, at: b.computed_at });
          if (search || tab === "notes") {
            const { map, audit } = await request("index", repo);
            if (!map && search) missing.push(name(repo));
            for (const [type, index] of [["Endpoint", map], ["Finding", audit]]) {
              if (index) for (const ep of index.rows) add(type, { ...ep, title: ep.route || ep.handler || ep.rule,
                branch: index.branch, sha: index.sha, at: index.at, stale: !index.current });
            }
          }
          if (search || !["saved", "watching"].includes(tab)) {
            const list = await request("list", repo);
            for (const t of list.traces) add("Trace", t);
            for (const n of list.notes) add("Note", n);
            for (const run of list.runs) add("Scan", { ...run, title: run.kind });
          }
        } catch (e) { errors.push(name(repo) + " — " + e.message); }
      }
    }
    await Promise.all([load(), load(), load()]);
    if (!status.isConnected || host.parentElement.hidden) return;
    if (errors.length) status.before(el("div", { class: "callout" }, errors.join(" · ")));
    if (missing.length) status.before(note("No cached map for " + missing.join(", ") + ". Open Repo map to analyze."));
    rows.sort((a, b) => (b.at || "").localeCompare(a.at || "") || a.repo.localeCompare(b.repo));
    if (!search && tab === "runs" && p.id) {
      const run = rows.find(r => r.type === "Scan" && r.id === p.id && (!p.repo || r.repo === p.repo));
      if (!run) { status.textContent = "Scan unavailable in this scope."; return; }
      status.textContent = [run.kind, run.scope || name(run.repo), run.sha, localTime(run.at), "Read-only"].join(" · ");
      try {
        const artifact = await request("open_run", run.repo, { id: run.id });
        if (area.isConnected) showArtifact(area, artifact);
      } catch (e) { status.textContent = e.message; }
      return;
    }
    if (!search && tab === "traces" && p.id) {
      const t = rows.find(r => r.type === "Trace" && r.id === p.id);
      if (!t) { status.textContent = "Trace unavailable in this scope."; return; }
      status.textContent = meta(t) + " · Snapshot without source excerpts";
      try {
        const { data } = await request("open_trace", t.repo, { id: t.id });
        if (area.isConnected) LCFlow.render(area, data);
      } catch (e) { status.textContent = e.message; }
      return;
    }

    const input = el("input", { type: "search", class: "inp", "aria-label": "Search workspace",
      placeholder: search ? "Route, handler, model, table or keyword" : "Filter " + (tab === "runs" ? "scans" : tabs[tab][0].toLowerCase() + tabs[tab].slice(1)), value: p.q || "" });
    const types = ["Endpoint", "Finding", "API", "Trace", "Note"];
    const type = field("Result type", option("", "All types"), ...types.map(t => option(t, t, p.type)));
    const method = field("HTTP method", option("", "Any method"), ...[...new Set(rows.flatMap(methods))]
      .sort().map(m => option(m, m, p.method)));
    const severity = field("Severity", option("", "Any severity"), ...["Critical", "High", "Medium", "Low"]
      .map((v, i) => option(["🔴","🟠","🟡","🟢"][i], v, p.severity)));
    const checkout = field("Filter repository", option("", "All in scope"),
      ...repos.map(r => option(r.repo, name(r.repo), p.checkout)));
    const filters = el("div", { class: "lib-fields" }, input, search ? [checkout, type, method, severity] : null);
    status.before(filters);
    const page = 50;
    let limit = p.limit || page;
    function target(r) {
      const scope = { repo: r.repo, branch: r.branch, working: !r.branch ? "1" : null };
      if (r.type === "API") return link("Open", "map", { ...scope, saved: "1", id: r.id });
      if (r.type === "Trace") return link("Open", "library", { tab: "traces", id: r.id });
      if (r.type === "Scan" && r.retained) return link("Open result", "library", { tab: "runs", id: r.id, repo: r.repo });
      if (["Endpoint", "Finding", "Snapshot"].includes(r.type)) return link("Open evidence", search ? "search" : "library",
        { tab, repo: r.repo, branch: r.branch, sha: r.sha, evidence: r.evidence, ref: r.ref, at: r.at,
          kind: r.type === "Snapshot" ? "snapshot" : r.type === "Finding" ? "audit" : "map" });
      return null;
    }
    function line(r) {
      const actions = el("div", { class: "ws-actions" });
      const open = target(r);
      if (open) actions.append(open);
      if (["Trace", "Endpoint", "Finding"].includes(r.type)) actions.append(button("Add note", () =>
        editNote({ repo: r.repo, ...reference(r) })));
      if (r.type === "Note") {
        const ref = r.target;
        const candidates = rows.filter(x => x.repo === r.repo && targets[x.type] && x.sha);
        const matches = r.detached ? [] : candidates.filter(x => targets[x.type] === ref.kind && (ref.ref ? x.id === ref.ref :
          x.sha === r.sha && (x.branch || "") === r.branch && (x.route || "") === ref.route &&
          ["handler", "loc", "rule", "evidence"].every(k => !ref[k] || ref[k] === x[k])));
        if (matches.length === 1 && ref.kind === "snapshot" && ref.evidence) {
          actions.append(target({ ...r, ...ref, type: "Snapshot" }));
        } else if (matches.length === 1 && matches[0].sha === r.sha) actions.append(target(matches[0]));
        else if (!r.detached && ref.evidence && ["finding", "endpoint"].includes(ref.kind)) {
          actions.append(el("span", { class: "chip" }, "Historical"),
            target({ ...r, ...ref, type: ref.kind === "finding" ? "Finding" : "Endpoint" }));
        } else actions.append(el("span", { class: "chip" }, "Detached"));
        actions.append(button("Relink", () => relink(r, candidates)), button("Edit", () => editNote(r)));
      }
      if (["Note", "Trace"].includes(r.type)) actions.append(button("Delete", async () => {
        if (!confirm("Delete this " + r.type.toLowerCase() + "?")) return;
        try {
          await request("remove_" + r.type.toLowerCase(), r.repo, { id: r.id });
          rows.splice(rows.indexOf(r), 1); draw();
        } catch (e) { status.textContent = e.message; }
      }, "ghost"));
      const secondary = r.body || [...new Set([r.why, r.handler, r.loc, ...(r.symbols || [])].filter(Boolean))].join(" · ");
      const kindName = { map: "Map scan", audit: "Findings scan", review: "Review", flow: "Trace" };
      const chip = r.type === "Scan" ? kindName[r.kind] || r.kind : r.type;
      return el("div", { class: "ws-item lib-row" }, el("span", { class: "chip" }, chip),
        el("div", { class: "detail" }, el("strong", null, r.type === "Scan" ? name(r.repo) :
          [risk[r.sev], ...methods(r), r.title].filter(Boolean).join(" ")),
          r.stale ? el("span", { class: "chip" }, "Out of date") : null,
          el("span", { class: "rmeta", title: r.repo }, r.type === "Scan" ? meta(r).split(" · ").slice(1).join(" · ") : meta(r)),
          secondary ? el("div", { class: "lib-body" }, secondary) : null,
          r.type === "API" ? el("span", { class: "note" }, r.watch ? "Watching · " : "", (r.state || "").replaceAll("_", " ")) : null,
          r.target?.original ? note("Originally linked to " + r.target.original.title + " · " +
            (r.target.original.branch || "Working tree") + " · " + shortSha(r.target.original.sha)) : null,
          r.type === "Scan" ? el("div", null, r.outcome === "done" ? "Done in " + r.seconds + " s" : r.outcome,
            r.retained || r.outcome !== "done" ? "" : " · result no longer kept") : null), actions);
    }
    function draw() {
      const q = input.value.toLowerCase().trim();
      const hits = rows.filter(r => (search ? (!checkout.value || checkout.value === r.repo) && types.includes(r.type) && (!type.value || r.type === type.value) &&
        (!method.value || r.methods?.includes(method.value)) && (!severity.value || severity.value === r.sev) :
        ({ saved: "API", watching: "API", notes: "Note", traces: "Trace", runs: "Scan" })[tab] === r.type &&
        (tab !== "watching" || r.watch)) &&
        [r.title, r.repo, r.handler, r.loc, r.rule, r.why, r.body, ...(r.symbols || [])].join(" ").toLowerCase().includes(q));
      status.textContent = hits.length ? hits.length + (hits.length === 1 ? " result" : " results") :
        q || search ? "No matches in this scope." : ({ saved: "Bookmark an endpoint in Repo map to keep its graph.",
          watching: "No watched APIs. Open a saved API and choose Watch changes.", notes: "Add a note to an endpoint, finding or saved trace.",
          traces: "Run a single-repository trace and choose Save trace.", runs: "No scans recorded yet." })[tab];
      area.hidden = !hits.length;
      area.replaceChildren(...hits.slice(0, limit).map(line));
      if (hits.length > limit) area.append(button("Show more", () => { limit += page; draw(); }));
      remembered.set(memoryKey, { q: input.value, type: type.value, checkout: checkout.value,
        method: method.value, severity: severity.value, limit });
    }
    filters.oninput = () => {
      limit = page;
      // the typed query is remembered; drop the palette's ?q= so going back does not bring the old one back
      if (search && location.hash !== "#search") history.replaceState(null, "", "#search");
      draw();
    };
    draw();
    if (search) input.focus({ preventScroll: true });
  }
  return { collections, render, saveTrace, editNote, coverageControls, coverage };
};
