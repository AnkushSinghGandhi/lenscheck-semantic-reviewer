/* Rules a repo already follows: discovered from its history (a saved job, Refresh to recompute), each with
   how often it holds, its known exceptions, a semantic blame, and Confirm, which opens a pull request in that
   repo adding the rule to .lenscheck/invariants.json (lead or admin, needs LENSCHECK_REPO_WRITE_TOKEN).

   State lives in the URL: #inv?repo=o/n&rule=<id> (a drilled-into rule is highlighted).
   Mounted by dashboard.html, inside the Invariants section, on the hosted dashboard only. */
(function () {
  "use strict";
  const L = window.LC, el = L.el;
  const KEY = { critical: "crit", high: "high", medium: "med", low: "low" };
  const BLAMEABLE = id => id === "auth-before-write" || id === "pii-egress-authed" || id.indexOf("auth-group:") === 0;
  let S = null;

  function drawPicker() {
    const box = S.pick;
    box.textContent = "";
    const repo = el("input", { class: "inp", list: "auRepos", placeholder: L.repoHint, "aria-label": "Repository",
                               autocomplete: "off", value: S.repo });
    const go = () => {
      const r = repo.value.trim();
      if (!L.repoOk(r)) { S.status.textContent = "Type a repo: " + L.repoHint; return; }
      S.repo = r; S.rule = ""; show();
    };
    repo.addEventListener("change", go);
    // desktop: the scope picks the repo and opening the page finds its rules, so only a rerun is left to offer
    if (L.desktop) { if (S.repo) box.append(el("button", { class: "btn", type: "button", onclick: refresh }, "Refresh")); return; }
    box.append(L.repoField(repo), el("button", { class: "btn pri", type: "button", onclick: go }, "Find its rules"));
    if (S.repo) box.append(el("button", { class: "btn", type: "button", onclick: refresh }, "Refresh"));
  }

  const path = () => "api/invariants?repo=" + encodeURIComponent(S.repo);
  function stop() {
    if (!S) return;
    if (S.stop) { S.stop(); S.stop = null; }
    Object.values(S.blames).forEach(s => s());
    S.blames = {};
  }
  function show() {
    stop();
    drawPicker();
    L.setParams("inv", { repo: S.repo, rule: S.rule });
    S.body.textContent = ""; S.shown = null;
    if (!S.repo) { S.status.textContent = "Pick a repo to find the rules its code already follows."; return; }
    S.status.textContent = "Loading the saved discovery…";
    S.stop = LCJobs.show(path(), onView, e => { if (S) S.status.textContent = "Error: " + e.message; });
  }
  function refresh() {
    if (!S.repo) return;
    stop();
    const mine = S;
    LCJobs.refresh({ kind: "invariants", repo: S.repo }, path(), onView, e => { if (S) S.status.textContent = "Error: " + e.message; })
      .then(s => { if (typeof s !== "function") return; if (S === mine) S.stop = s; else s(); });
  }
  function onView(v) {
    if (!S) return;
    S.status.textContent = LCJobs.note(v) + (v.state === "running" && !v.data ? " (walks the git history: a few minutes on a big repo)" : "");
    S.confirm = { ok: !!v.can_confirm, note: v.confirm_note || "" };
    const key = v.sha + "|" + v.computed_at;
    if (v.data && key !== S.shown) { S.shown = key; draw(v.data); }
  }

  function draw(d) {
    const b = S.body, done = new Set(d.confirmed_ids || []);
    b.textContent = "";
    if (!S.confirm.ok) b.append(el(L.desktop ? "p" : "div", { class: L.desktop ? "note" : "callout" }, S.confirm.note));
    const cands = d.candidates || [];
    if (!cands.length) { b.append(el("p", { class: "note" }, "No rule holds across this repo's history yet.")); return; }
    const t = el("table", { class: "t" });
    t.append(el("thead", null, el("tr", null, ["Rule", "Holds", "Known exceptions", ""].map(h => el("th", { scope: "col" }, h)))));
    const tb = el("tbody");
    cands.forEach(c => {
      const obs = c.observed || {}, exc = c.baseline_exceptions || [];
      const slot = el("div", { class: "note mono", style: "white-space:pre-wrap" });
      const acts = el("div", { class: "drill" });
      if (done.has(c.id)) acts.append(el("span", { class: "st ok" }, "Confirmed"));
      else if (S.confirm.ok) acts.append(el("button", { class: "btn", type: "button", onclick: ev => confirm(c, ev.currentTarget, slot) }, "Confirm →"));
      if (BLAMEABLE(c.id)) acts.append(el("button", { class: "btn", type: "button", onclick: () => blame(c, slot) }, "Blame"));
      const row = el("tr", { id: "inv-" + c.id.replace(/[^\w-]/g, "_") },
        el("td", null, el("div", null, L.sevBadge(KEY[c.severity] || c.severity), " ", c.statement),
          el("div", { class: "note" }, (c.kind || "") + " · " + c.id), slot),
        el("td", null, obs.ratio != null ? obs.ok + "/" + obs.total + " (" + Math.round(obs.ratio * 100) + "%)" : "—"),
        el("td", null, exc.length ? exc.slice(0, 4).map(x => el("div", null, el("code", null, x.route))) : "none",
          exc.length > 4 ? el("div", { class: "note" }, "+" + (exc.length - 4) + " more") : null),
        el("td", null, acts));
      if (c.id === S.rule) row.style.outline = "2px solid var(--acc)";
      tb.append(row);
    });
    t.append(tb);
    b.append(el("div", { class: "tw" }, t));
    if (S.rule) { const r = document.getElementById("inv-" + S.rule.replace(/[^\w-]/g, "_")); if (r) r.scrollIntoView({ block: "center" }); }
  }

  function blame(c, slot) {
    if (S.blames[c.id]) S.blames[c.id]();
    slot.textContent = "Blaming… walks the git history, a moment";
    S.blames[c.id] = LCJobs.show("api/blame?repo=" + encodeURIComponent(S.repo) + "&id=" + encodeURIComponent(c.id), v => {
      if (v.data) slot.textContent = v.data.text || "It never broke in the sampled history.";
      else if (v.state === "failed") slot.textContent = "Blame failed: " + (v.error || "unknown");
    }, e => { slot.textContent = "Error: " + e.message; });
  }

  function confirm(c, btn, slot) {
    const local = L.mode === "local";          // local: the rules file this server was started with; hosted: a PR
    btn.disabled = true;
    slot.textContent = local ? "Adding it to the rules file…" : "Opening a pull request…";
    LCJobs.request("api/invariants/confirm", { method: "POST", headers: { "Content-Type": "application/json", "X-Lenscheck": "1" },
                                               body: JSON.stringify({ repo: S.repo, id: c.id }) }).then(r => {
      slot.textContent = "";
      if (local) slot.append("Added to ", el("code", null, r.file), ". Commit it: a review checks the rules on its base branch.");
      else slot.append("Pull request opened: ", el("a", { href: r.url, target: "_blank", rel: "noopener" }, "#" + r.pr),
        ". The rule is enforced once it is merged.");
    }).catch(e => { btn.disabled = false; slot.textContent = "Could not confirm: " + e.message; });
  }

  function mount(host, p) {
    unmount();
    S = { repo: p.repo || L.defaultRepo, rule: p.rule || "", stop: null, blames: {}, shown: null, confirm: { ok: false, note: "" } };
    host.textContent = "";
    S.pick = el("div", { class: "ip-pick", role: "group", "aria-label": "Repository" });
    S.status = el("p", { class: "note", role: "status", "aria-live": "polite" });
    S.body = el("div");
    host.append(...(L.desktop ? [] : [el("h2", null, "Find the rules a repo already follows"),     // the page head says it
      el("p", { class: "sub" }, "Discovered from its history. Confirm one to make it a team rule (" +
        (L.mode === "local" ? "added to this server's rules file" : "a pull request on .lenscheck/invariants.json") +
        "); today's breaks stay as known exceptions, so only new ones fire.")]),
      S.pick, S.status, S.body);
    L.repos().then(() => { if (S && !S.repo) S.repo = L.defaultRepo; if (S) show(); });
  }
  function unmount() { stop(); S = null; }

  window.LCViews = window.LCViews || {};
  window.LCViews.invariants = { mount: mount, unmount: unmount };
})();
