/* Flow: one entrypoint (or a saved journey) traced step by step: overview, story lanes, table timeline,
   every step with its source. Drawn by flow.js, the same renderer as the exported flow page.

   State lives in the URL: #flow?repo=o/n&q=orders/&branch=dev (or &journey=signup.yaml, &pick=2 when several
   entrypoints match), plus &others=o/b,o/c to follow its calls into other repos.
   The server traces the exact commit (or, local, the working tree) in a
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
      const r = repo.value.trim(), next = { repo: r, branch: branch.value.trim(), others: others.value.trim() };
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
    S.opts.textContent = "";
    if (L.desktop) {
      // one toolbar row like Repo map's; the repo comes from the scope, other repos are ticked below like Review's reach
      q.placeholder = "Route, handler or command:name";
      box.append(seg, q, S.entries, S.journey, el("label", { class: "mv-branch" }, "Branch", branch),
        el("button", { class: "btn pri", type: "button", onclick: go }, "Trace"),
        el("button", { class: "btn", type: "button", onclick: refresh }, "Refresh"));
      branch.placeholder = "working tree";
      const on = new Set((S.p.others || "").split(",").filter(Boolean));
      const cands = (L.desktop.ready() ? L.desktop.openRepos() : []).filter(r => r !== S.p.repo);
      if (cands.length) S.opts.append(el("span", null, "Also follow its calls into"), ...cands.map(r => {
        const cb = el("input", { type: "checkbox", checked: on.has(r) });
        cb.addEventListener("change", () => {
          if (cb.checked) on.add(r); else on.delete(r);
          others.value = [...on].sort().join(",");
          if (traceable()) go();
        });
        return el("label", { title: r }, cb, L.desktop.name(r));
      }));
    } else box.append(...[L.tools ? null : el("a", { class: "btn", href: "#flow" }, "← All entrypoints"),   // no catalog without data
      L.repoField(repo), seg, q, S.entries, S.journey, branch, L.repoField(others, { multiple: true }),
      el("button", { class: "btn pri", type: "button", onclick: go }, "Trace"),
      el("button", { class: "btn", type: "button", onclick: refresh }, "Refresh")].filter(Boolean));
    fillCands();

    if (window.previewExplanation && !L.desktop) {
      const ex = el("input", { type: "checkbox", checked: S.assistance });
      ex.addEventListener("change", () => { S.assistance = ex.checked; explainButton(); });
      S.opts.append(el("label", { "data-g": "fl-source" }, ex, " Offer AI explanations for this trace"));
    }
  }

  function explainButton() {
    S.opts.querySelector("[data-assist]")?.remove();
    if (!window.previewExplanation || !S.result || S.p.others || S.result.state !== "fresh" ||
        S.result.data?.ambiguous || !(L.desktop ? L.desktop.assistance() : S.assistance)) return;
    const selection = { ...S.p, kind: "flow", sha: S.result.sha };
    S.opts.append(el("button", { type: "button", class: "btn", "data-assist": "flow",
      onclick: () => window.previewExplanation(selection) }, "Ask AI"));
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
    S.result = null;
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
    const mine = S, body = Object.assign({ kind: "flow" }, S.p);
    LCJobs.refresh(body, "api/flow?" + query(), onView, onError)
      .then(s => { if (typeof s !== "function") return; if (S === mine) S.stop = s; else s(); });
  }
  function onView(v) {
    if (!S) return;
    S.result = v;
    S.opts.querySelector("[data-save-trace]")?.remove();
    if (L.desktop && v.data?.flow?.steps?.length && !v.data.ambiguous && !S.p.others)
      S.opts.append(L.desktop.library.saveTrace(S.p, v));
    explainButton();
    S.status.textContent = LCJobs.note(v);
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
    L.desktop?.restored();
  }

  function mount(host, p) {
    unmount();
    S = { p: { repo: p.repo || L.defaultRepo, q: p.q || "", journey: p.journey || "",
               branch: p.branch || "", pick: p.pick || "", others: p.others || "" },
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
