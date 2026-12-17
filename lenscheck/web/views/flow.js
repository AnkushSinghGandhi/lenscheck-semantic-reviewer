/* Flow: one entrypoint (or a saved journey) traced step by step: overview, story lanes, table timeline,
   every step with its source. Drawn by flow.js, the same renderer as the exported flow page.

   State lives in the URL: #flow?repo=o/n&q=orders/&branch=dev (or &journey=signup.yaml, &pick=2 when several
   entrypoints match). The hosted server takes owner/name only and traces the exact commit in a background job.
   Mounted by dashboard.html inside the Flow section, in place of the catalog. */
(function () {
  "use strict";
  const L = window.LC, el = L.el;
  let S = null;

  function drawPicker() {
    const box = S.pick, p = S.p;
    box.textContent = "";
    const repo = el("input", { class: "inp", list: "auRepos", placeholder: L.repoHint, "aria-label": "Repository",
                               autocomplete: "off", value: p.repo || "" });
    const q = el("input", { class: "inp", placeholder: "route, handler, command:x…", "aria-label": "Entrypoint",
                            value: p.q || "", style: "min-width:240px" });
    const branch = el("input", { class: "inp", placeholder: L.branchHint, "aria-label": "Branch or commit",
                                 value: p.branch || "", style: "width:150px" });
    const go = () => {
      const r = repo.value.trim();
      if (!L.repoOk(r)) { S.status.textContent = "Type a repo: " + L.repoHint; return; }
      if (!q.value.trim()) { S.status.textContent = "Type an entrypoint: a route, a handler or command:name"; return; }
      S.p = { repo: r, q: q.value.trim(), branch: branch.value.trim() };
      show();
    };
    [repo, q, branch].forEach(i => i.addEventListener("keydown", e => { if (e.key === "Enter") go(); }));
    box.append(el("a", { class: "btn", href: "#flow" }, "← All entrypoints"), repo, q, branch,
      el("button", { class: "btn pri", type: "button", onclick: go }, "Trace"),
      el("button", { class: "btn", type: "button", onclick: refresh }, "Refresh"));
  }

  const query = () => new URLSearchParams(Object.entries(S.p).filter(([, v]) => v)).toString();
  function stop() { if (S && S.stop) { S.stop(); S.stop = null; } }
  function show() {
    stop();
    drawPicker();
    L.setParams("flow", S.p);
    S.out.textContent = ""; S.shown = null;
    if (!S.p.repo || !(S.p.q || S.p.journey)) { S.status.textContent = "Pick a repo and an entrypoint to trace."; return; }
    S.status.textContent = "Loading the saved trace…";
    S.stop = LCJobs.show("api/flow?" + query(), onView, e => { if (S) S.status.textContent = "Error: " + e.message; });
  }
  function refresh() {
    stop();
    const mine = S;
    LCJobs.refresh(Object.assign({ kind: "flow" }, S.p), "api/flow?" + query(), onView,
      e => { if (S) S.status.textContent = "Error: " + e.message; })
      .then(s => { if (typeof s !== "function") return; if (S === mine) S.stop = s; else s(); });
  }
  function onView(v) {
    if (!S) return;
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
  }

  function mount(host, p) {
    unmount();
    S = { p: { repo: p.repo || (L.mode === "local" ? L.defaultRepo : ""), q: p.q || "", journey: p.journey || "", branch: p.branch || "", pick: p.pick || "" },
          stop: null, shown: null };
    host.textContent = "";
    S.pick = el("div", { class: "ip-pick", role: "group", "aria-label": "Entrypoint to trace" });
    S.status = el("p", { class: "note", role: "status", "aria-live": "polite" });
    S.out = el("div");
    host.append(S.pick, S.status, S.out);
    L.repos();
    show();
  }
  function unmount() { stop(); S = null; }

  window.LCViews = window.LCViews || {};
  window.LCViews.flow = { mount: mount, unmount: unmount };
})();
