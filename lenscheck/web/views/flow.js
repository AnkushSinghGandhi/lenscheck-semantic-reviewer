/* Flow: one entrypoint (or a saved journey) traced step by step: overview, story lanes, table timeline,
   every step with its source. Drawn by flow.js, the same renderer as the exported flow page.

   State lives in the URL: #flow?repo=o/n&q=orders/&branch=dev (or &journey=signup.yaml, &pick=2 when several
   entrypoints match), plus &others=o/b,o/c to follow its calls into other repos and, on your own machine,
   &explain=1 for Claude's explanation. The server traces the exact commit (or, local, the working tree) in a
   background job. Mounted by dashboard.html inside the Flow section, in place of the catalog. */
(function () {
  "use strict";
  const L = window.LC, el = L.el;
  const MODES = [["entry", "Entrypoint"], ["journey", "Journey"]];
  let S = null;

  function drawPicker() {
    const box = S.pick, p = S.p;
    box.textContent = "";
    const repo = el("input", { class: "inp", list: "auRepos", placeholder: L.repoHint, "aria-label": "Repository",
                               autocomplete: "off", value: p.repo || "" });
    const q = el("input", { class: "inp", list: "flowEntries", placeholder: "route, handler, command:x…",
                            "aria-label": "Entrypoint", value: p.q || "", style: "min-width:240px", hidden: S.mode !== "entry" });
    S.entries = el("datalist", { id: "flowEntries" });
    S.journey = el("select", { "aria-label": "Journey", hidden: S.mode !== "journey", "data-g": "fl-journey" });
    const seg = el("div", { class: "seg", role: "group", "aria-label": "Trace" }, MODES.map(([k, label]) =>
      el("button", { type: "button", "aria-pressed": String(S.mode === k), onclick: ev => {
        S.mode = k; q.hidden = k !== "entry"; S.journey.hidden = k !== "journey";
        seg.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(b === ev.currentTarget)));
      } }, label)));
    const branch = el("input", { class: "inp", placeholder: L.branchHint, "aria-label": "Branch or commit",
                                 value: p.branch || "", style: "width:150px" });
    const others = el("input", { class: "inp", list: "auRepos", placeholder: "other repos (optional)",
                                 "aria-label": "Other repos to follow, comma-separated", value: p.others || "" });
    const go = () => {
      const r = repo.value.trim(), next = { repo: r, branch: branch.value.trim(), others: others.value.trim(), explain: S.p.explain };
      if (!L.repoOk(r)) { S.status.textContent = "Type a repo: " + L.repoHint; return; }
      if (S.mode === "journey") {
        if (!S.journey.value) { S.status.textContent = "Pick a saved journey (from .lenscheck/journeys or .flows)."; return; }
        next.journey = S.journey.value;
      } else {
        if (!q.value.trim()) { S.status.textContent = "Type an entrypoint: a route, a handler or command:name"; return; }
        next.q = q.value.trim();
      }
      S.p = next;
      show();
    };
    repo.addEventListener("change", () => { const v = repo.value.trim(); if (v !== S.p.repo) { S.p = Object.assign({}, S.p, { repo: v }); loadCands(); } });
    [repo, q, branch, others].forEach(i => i.addEventListener("keydown", e => { if (e.key === "Enter") go(); }));
    box.append(...[L.tools ? null : el("a", { class: "btn", href: "#flow" }, "← All entrypoints"),   // no catalog without data
      repo, seg, q, S.entries, S.journey, branch, others,
      el("button", { class: "btn pri", type: "button", onclick: go }, "Trace"),
      el("button", { class: "btn", type: "button", onclick: refresh }, "Refresh")].filter(Boolean));
    fillCands();

    S.opts.textContent = "";
    if (L.mode === "local") {          // Claude runs on your own machine only
      const ex = el("input", { type: "checkbox", checked: p.explain === "1" });
      ex.addEventListener("change", () => { S.p = Object.assign({}, S.p, { explain: ex.checked ? "1" : "" }); });
      S.opts.append(el("label", { "data-g": "fl-source" }, ex, " Explain with Claude: a few minutes the first time, " +
        "then cached; Refresh asks again"));
    }
  }

  /* the picker's suggestions: saved journeys, and (local) the repo's entrypoints */
  function loadCands() {
    S.cands = {};
    fillCands();
    if (!S.p.repo) return;
    const mine = S, repo = S.p.repo;
    LCJobs.request("api/flow/candidates?repo=" + encodeURIComponent(repo))
      .then(d => { if (S === mine && S.p.repo === repo) { S.cands = d; fillCands(); } }).catch(() => {});
  }
  function fillCands() {
    const js = (S.cands.journeys || []).filter(j => !j.error);
    S.entries.replaceChildren(...(S.cands.entries || []).map(e =>
      el("option", { value: e.kind === "http" ? e.handler : e.route }, e.kind + " " + (e.route || ""))));
    S.journey.replaceChildren(el("option", { value: "" }, js.length ? "Journey…" : "No saved journeys"),
      ...js.map(j => el("option", { value: j.file, selected: j.file === S.p.journey }, (j.title || j.name) + " · " + j.steps + " steps")));
  }

  const query = () => new URLSearchParams(Object.entries(S.p).filter(([, v]) => v)).toString();
  const traceable = () => !!S.p.repo && !!(S.p.q || S.p.journey);
  function onError(e) { if (S) S.status.textContent = "Error: " + e.message; }
  function stop() { if (S && S.stop) { S.stop(); S.stop = null; } }
  function show() {
    stop();
    drawPicker();
    L.setParams("flow", S.p);
    S.out.textContent = ""; S.shown = null;
    if (!traceable()) { S.status.textContent = "Pick a repo, then an entrypoint or a saved journey to trace."; return; }
    S.status.textContent = "Loading the saved trace…";
    S.stop = LCJobs.show("api/flow?" + query(), onView, onError);
  }
  function refresh() {
    if (!traceable()) return;
    stop();
    const mine = S, body = Object.assign({ kind: "flow" }, S.p, S.p.explain ? { refresh: "1" } : {});   // a new explanation
    LCJobs.refresh(body, "api/flow?" + query(), onView, onError)
      .then(s => { if (typeof s !== "function") return; if (S === mine) S.stop = s; else s(); });
  }
  function onView(v) {
    if (!S) return;
    const m = (v.data && v.data.narrative_meta) || {};
    let note = LCJobs.note(v);
    if (S.p.explain && v.state === "running") note += " · Claude explains it: a few minutes when it is not cached";
    if (m.source && m.source !== "facts") note += " · explained by " + m.source.replace("claude:", "") + (m.cached ? " (cached)" : "");
    else if (S.p.explain && v.data && !v.data.ambiguous) note += " · Claude could not explain it, so these are the facts only";
    S.status.textContent = note;
    const key = v.sha + "|" + v.computed_at;
    if (!v.data || key === S.shown) return;
    S.shown = key;
    S.out.textContent = "";
    if (v.data.ambiguous) {          // several entrypoints match: let the person pick one
      S.out.append(el("p", { class: "note" }, "Several entrypoints match “" + S.p.q + "”. Pick one:"),
        el("div", { class: "drill" }, v.data.ranked.map((c, i) => el("button", { class: "btn", type: "button",
          onclick: () => { S.p = Object.assign({}, S.p, { pick: String(i + 1) }); show(); } },
          (i + 1) + ". " + c.kind + " " + (c.route || "") + " → " + c.handler))));
      return;
    }
    LCFlow.render(S.out, v.data);
  }

  function mount(host, p) {
    unmount();
    S = { p: { repo: p.repo || L.defaultRepo, q: p.q || "", journey: p.journey || "",
               branch: p.branch || "", pick: p.pick || "", others: p.others || "",
               explain: L.mode === "local" && p.explain === "1" ? "1" : "" },
          mode: p.journey ? "journey" : "entry", cands: {}, stop: null, shown: null };
    host.textContent = "";
    S.pick = el("div", { class: "ip-pick", role: "group", "aria-label": "Entrypoint to trace" });
    S.opts = el("div", { class: "ip-others" });
    S.status = el("p", { class: "note", role: "status", "aria-live": "polite" });
    S.out = el("div");
    host.append(S.pick, S.opts, S.status, S.out);
    const mine = S;
    L.repos().then(() => { if (S === mine && !S.p.repo && L.defaultRepo) { S.p.repo = L.defaultRepo; show(); loadCands(); } });
    show();
    loadCands();
  }
  function unmount() { stop(); S = null; }

  window.LCViews = window.LCViews || {};
  window.LCViews.flow = { mount: mount, unmount: unmount };
})();
