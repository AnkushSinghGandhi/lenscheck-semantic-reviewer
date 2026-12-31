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
      if (!(e instanceof TypeError) || !["index", "list", "open_trace"].includes(action)) throw e;
      return api("api/library", body);
    }
  }
  const methods = row => (row.methods || []).filter(m => /^[A-Z]+$/.test(m));
  const tabs = { saved: "Saved APIs", watching: "Watchlist", traces: "Saved traces", notes: "Notes", runs: "Scan history" };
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

  const remembered = new Map();
  async function render(host, repos, p, search) {
    const tab = Object.hasOwn(tabs, p.tab) ? p.tab : "saved";
    const memoryKey = search ? "search" : tab;
    // Restore filters when returning from evidence, without storing note text in the URL.
    p = { ...remembered.get(memoryKey), ...p };
    const title = el("h1", null, search ? "Global search" : "Library");
    const head = el("div", { class: "head" }, el("div", null, title,
      note(search ? "Search analyzed endpoints, symbols, tables, findings and saved items." :
        "Saved on this computer. Opening library items runs no analysis.")));
    const status = note("Loading…"), area = el("div", { class: "card" });
    host.replaceChildren(head);
    if (!search) host.append(el("nav", { class: "ws-tabs lib-tabs", "aria-label": "Library" },
      Object.entries(tabs).map(([key, text]) => el("a", { href: hashOf("library", { tab: key }),
        "aria-current": key === tab ? "page" : null }, text))));
    host.append(status, area);
    if (!repos.length) { status.textContent = "Choose a repository or collection with open checkouts."; return; }
    const rows = [], missing = [], errors = [];
    // Bound concurrent reads on large workspaces.
    const pending = repos.slice();
    async function load() {
      while (pending.length && status.isConnected) {
        const r = pending.shift(), repo = r.repo;
        const add = (type, data) => rows.push({ ...data, type, repo });
        try {
          for (const b of r.bookmarks || []) add("API", { ...b, title: b.route, at: b.computed_at });
          if (search) {
            for (const f of r.rows || []) add("Finding", { ...f, title: f.route || f.handler, at: r.computed_at,
              stale: r.state !== "fresh" });
            const { map } = await request("index", repo);
            if (!map) missing.push(name(repo));
            else for (const ep of map.rows) add("Endpoint", { ...ep, title: ep.route || ep.handler,
              branch: map.branch, sha: map.sha, at: map.at, stale: !map.current });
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
      placeholder: search ? "Route, handler, model, table or keyword" : "Filter " + tabs[tab].toLowerCase(), value: p.q || "" });
    const types = ["Endpoint", "Finding", "API", "Trace", "Note"];
    const type = field("Result type", option("", "All types"), ...types.map(t => option(t, t, p.type)));
    const method = field("HTTP method", option("", "Any method"), ...[...new Set(rows.flatMap(methods))]
      .sort().map(m => option(m, m, p.method)));
    const severity = field("Severity", option("", "Any severity"), ...["Critical", "High", "Medium", "Low"]
      .map((v, i) => option(["🔴","🟠","🟡","🟢"][i], v, p.severity)));
    const filters = el("div", { class: "lib-fields" }, input, search ? [type, method, severity] : null);
    status.before(filters);
    const page = 50;
    let limit = page;
    function target(r) {
      const scope = { repo: r.repo, branch: r.branch, working: !r.branch ? "1" : null };
      if (r.type === "API") return link("Open", "map", { ...scope, saved: "1", id: r.id });
      if (r.type === "Trace") return link("Open", "library", { tab: "traces", id: r.id });
      if (r.type === "Endpoint") return link("Repo map", "map", { ...scope, q: r.route });
      if (r.type === "Finding") return link("Finding", "audit", { last: r.repo, search: r.route || r.handler });
      return null;
    }
    function line(r) {
      const actions = el("div", { class: "ws-actions" });
      const open = target(r);
      if (open) actions.append(open);
      if (r.type === "Trace") actions.append(button("Add note", () => editNote({ repo: r.repo, kind: "trace",
        title: r.title, branch: r.branch, sha: r.sha, ref: r.id })));
      if (r.type === "Note") {
        const ref = r.target;
        const original = rows.find(x => x.repo === r.repo && x.id === ref.ref && ["API", "Trace"].includes(x.type));
        if (original) actions.append(target(original));
        else if (ref.ref) actions.append(el("span", { class: "note" }, "Detached"));
        else if (ref.route) actions.append(target({ ...r, type: ref.kind === "finding" ? "Finding" : "Endpoint", route: ref.route }));
        actions.append(button("Edit", () => editNote(r)));
      }
      if (["Note", "Trace"].includes(r.type)) actions.append(button("Delete", async () => {
        if (!confirm("Delete this " + r.type.toLowerCase() + "?")) return;
        try {
          await request("remove_" + r.type.toLowerCase(), r.repo, { id: r.id });
          rows.splice(rows.indexOf(r), 1); draw();
        } catch (e) { status.textContent = e.message; }
      }, "ghost"));
      const secondary = r.body || r.why || [...new Set([r.handler, r.loc, ...(r.symbols || [])].filter(Boolean))].join(" · ");
      return el("div", { class: "ws-item lib-row" }, el("span", { class: "chip" }, r.type),
        el("div", { class: "detail" }, el("strong", null, [r.sev, ...methods(r), r.title].filter(Boolean).join(" ")),
          r.stale ? el("span", { class: "chip" }, "Out of date") : null,
          el("span", { class: "rmeta", title: r.repo }, meta(r)),
          secondary ? el("div", { class: "lib-body" }, secondary) : null,
          r.type === "API" ? el("span", { class: "note" }, r.watch ? "Watching · " : "", (r.state || "").replaceAll("_", " ")) : null,
          r.type === "Scan" ? el("div", null, r.outcome, " · ", r.seconds, " s") : null), actions);
    }
    function draw() {
      const q = input.value.toLowerCase().trim();
      const hits = rows.filter(r => (search ? types.includes(r.type) && (!type.value || r.type === type.value) &&
        (!method.value || r.methods?.includes(method.value)) && (!severity.value || severity.value === r.sev) :
        ({ saved: "API", watching: "API", notes: "Note", traces: "Trace", runs: "Scan" })[tab] === r.type &&
        (tab !== "watching" || r.watch)) &&
        [r.title, r.repo, r.handler, r.loc, r.rule, r.why, r.body, ...(r.symbols || [])].join(" ").toLowerCase().includes(q));
      status.textContent = hits.length ? hits.length + (hits.length === 1 ? " result" : " results") :
        q || search ? "No matches in this scope." : ({ saved: "Bookmark an endpoint in Repo map to keep its graph.",
          watching: "Choose Watch changes on a saved API.", notes: "Add a note to an endpoint, finding or saved trace.",
          traces: "Run a single-repository trace and choose Save trace.", runs: "No scans recorded yet." })[tab];
      area.hidden = !hits.length;
      area.replaceChildren(...hits.slice(0, limit).map(line));
      if (hits.length > limit) area.append(button("Show more", () => { limit += page; draw(); }));
    }
    filters.oninput = () => {
      limit = page;
      remembered.set(memoryKey, { q: input.value, type: type.value, method: method.value, severity: severity.value });
      draw();
    };
    draw();
    if (search) input.focus({ preventScroll: true });
  }
  return { collections, render, saveTrace, editNote };
};
