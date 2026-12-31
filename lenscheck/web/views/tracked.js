/* Tracked: findings someone marked from the Audit, with their status (open → resolved → verified). A person marks
   one resolved; only Recheck verifies it: the server runs the audit on the newest code (locally: the working tree)
   and verifies the finding when it is gone or below high. The list lives on the server (tracked.json); this page
   polls it while a recheck runs. State in the URL: #tracked?status=all. Mounted by dashboard.html (window.LC). */
(function () {
  "use strict";
  const L = window.LC, el = L.el;
  const KEY = { "🔴": "crit", "🟠": "high", "🟡": "med", "🟢": "low" };
  const STATUS = { open: ["new", "Open"], resolved: ["gf", "Resolved"], verified: ["ok", "Verified"] };
  const FILTERS = [["open", "Open"], ["resolved", "Resolved"], ["verified", "Verified"], ["all", "All"]];
  const VERDICT = { still: "Still there", fixed: "Fixed", gone: "Gone", failed: "Failed" };
  let S = null;

  const post = body => LCJobs.request("api/tracked", { method: "POST", body: JSON.stringify(body),
    headers: { "Content-Type": "application/json", "X-Lenscheck": "1" } });
  const pending = it => !!(it.recheck && it.recheck.state === "pending");
  const repoName = r => L.mode === "local" ? r.replace(/\/+$/, "").split("/").pop() : r;   // a local path is long

  /* ---- loading ---- */
  function show(d) { if (!S) return; S.items = (d.items || []).filter(it => !L.desktop || L.desktop.inScope(it)); S.err = ""; draw(); poll(); }
  function fail(e) { if (S) { S.err = e.message; draw(); } }
  function load() { LCJobs.request("api/tracked").then(show).catch(fail); }
  function poll() {             // a recheck is an audit job: ask again until every verdict is in
    clearTimeout(S.timer);
    if (S.items.some(pending)) S.timer = setTimeout(load, 2500);
  }
  function act(body, btn) {
    if (btn) btn.disabled = true;
    post(body).then(show).catch(e => { if (btn) btn.disabled = false; fail(e); });
  }

  /* ---- the page ---- */
  function recheckText(rc) {
    if (!rc) return "Never rechecked.";
    if (rc.state === "pending") return "Rechecking: an audit of the newest code is running…";
    const at = rc.sha ? " at " + L.shortSha(rc.sha) : "";
    if (rc.verdict === "failed") return "Recheck failed: " + (rc.error || "unknown error");
    if (rc.verdict === "gone") return "Gone" + at + ": the endpoint is not there any more (removed, or renamed: check the new route).";
    if (rc.verdict === "fixed") return "Fixed" + at + (rc.sev ? ": now " + rc.sev + " " + (rc.why || "") : ": the rule break is gone.");
    return "Still there" + at + ": " + (rc.sev || "") + " " + (rc.why || "");
  }

  function visible() {
    const q = S.q.toLowerCase();
    return S.items.filter(it => (S.status === "all" || it.status === S.status) &&
      (!q || [it.repo, it.branch, it.route, it.handler, it.rule, it.why, it.note].join(" ").toLowerCase().includes(q)));
  }

  function draw() {
    const host = S.host, counts = { all: S.items.length };
    host.textContent = "";
    S.items.forEach(it => { counts[it.status] = (counts[it.status] || 0) + 1; });
    const q = el("input", { class: "inp", type: "search", placeholder: "Search repo, route, reason or note",
                            "aria-label": "Search tracked findings", value: S.q });
    q.addEventListener("input", () => { S.q = q.value; table(); });
    host.append(el("div", { class: "filters", role: "group", "aria-label": "Tracked filters" },
      el("div", { class: "seg" }, FILTERS.map(([k, label]) => el("button", { type: "button", "aria-pressed": String(S.status === k),
        onclick: () => { S.status = k; L.setParams("tracked", { status: k === "open" ? "" : k }); draw(); } },
        label + " " + (counts[k] || 0)))),
      q, el("button", { class: "btn", type: "button", onclick: load }, "Reload")));
    if (S.err) host.append(el("p", { class: "note", role: "alert" }, S.err));
    S.table = el("div");
    host.append(S.table);
    table();
  }

  function actions(it) {
    const box = el("div", { class: "drill" });
    if (it.status === "open")
      box.append(el("button", { class: "btn", type: "button", onclick: ev => {
        const note = window.prompt("What fixed it? (a PR, a commit, a short note — optional)", "");
        if (note !== null) act({ action: "resolve", id: it.id, note: note }, ev.currentTarget);
      } }, "Mark resolved"));
    else box.append(el("button", { class: "btn", type: "button", onclick: ev => act({ action: "reopen", id: it.id }, ev.currentTarget) }, "Reopen"));
    box.append(el("button", { class: "btn", type: "button", disabled: pending(it),
                              title: "Run the audit on the newest code and check this finding", onclick: ev => act({ action: "recheck", id: it.id }, ev.currentTarget) },
      pending(it) ? "Rechecking…" : "Recheck"),
      el("button", { class: "btn ghost", type: "button", "aria-label": "Stop tracking " + it.route,
                     onclick: ev => { if (window.confirm("Stop tracking " + it.route + "?")) act({ action: "remove", id: it.id }, ev.currentTarget); } }, "Remove"),
      L.drillBtns({ repo: it.repo, branch: it.branch, route: it.route, rule: it.rule || "", tables: [], others: [] }, ["map", "trace", "rule"]));
    return box;
  }

  function table() {
    const box = S.table, list = visible();
    box.textContent = "";
    const t = el("table", { class: "t" });
    t.append(el("thead", null, el("tr", null, ["Severity", "Repo · branch", "Finding", "Status", "Last recheck", "Actions"]
      .map(h => el("th", { scope: "col" }, h)))));
    const tb = el("tbody");
    list.forEach(it => {
      const st = STATUS[it.status] || STATUS.open, rc = it.recheck;
      tb.append(el("tr", null,
        el("td", null, L.sevBadge(KEY[it.sev])),
        el("td", { class: "mono", title: it.repo }, repoName(it.repo) + (it.branch ? " · " + it.branch : "")),
        el("td", null, el("code", null, it.route), it.kind === "rule" ? el("div", { class: "note" }, "team rule " + it.rule) : null,
          el("div", null, it.why || ""), it.loc ? el("div", { class: "note mono" }, it.loc) : null),
        el("td", null, el("span", { class: "st " + st[0] }, st[1]),
          el("div", { class: "note" }, "tracked by " + it.by + " · " + L.ago(it.at)),
          it.note ? el("div", { class: "note" }, "“" + it.note + "”") : null),
        el("td", null, el("span", { class: "st " + (pending(it) ? "gf run" : !rc ? "none" : rc.verdict === "still" || rc.verdict === "failed" ? "new" : "ok") },
          pending(it) ? "Running" : !rc ? "None" : VERDICT[rc.verdict] || rc.verdict),
          el("div", { class: "note" }, recheckText(rc) + (rc && rc.at && !pending(it) ? " · " + L.ago(rc.at) : ""))),
        el("td", null, actions(it))));
    });
    if (!list.length) tb.append(el("tr", null, el("td", { colspan: "6", class: "note" },
      S.items.length ? "Nothing here: try another filter." : "Nothing tracked yet. Press Track on a finding.")));
    t.append(tb);
    box.append(el("div", { class: "card" }, el("div", { class: "ch" }, el("div", null, el("h2", null, "Tracked findings"),
      el("p", { class: "sub" }, "Verified means a recheck found it gone or below high on the newest code. 🔴 → 🟠 is better, not fixed."))),
      el("div", { class: "tw" }, t)));
  }

  /* ---- mount / unmount ---- */
  function mount(host, p) {
    unmount();
    S = { host: host, items: [], status: FILTERS.some(f => f[0] === p.status) ? p.status : "open", q: "", err: "", timer: null };
    draw();
    load();
  }
  function unmount() { if (S) clearTimeout(S.timer); S = null; }

  window.LCViews = window.LCViews || {};
  window.LCViews.tracked = { mount: mount, unmount: unmount };
})();
