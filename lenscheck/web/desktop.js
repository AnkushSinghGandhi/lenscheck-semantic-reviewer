/* Loaded only by the dedicated desktop server. Overview and Findings share one read-only snapshot. */
window.createDesktop = function (L, config, go) {
  "use strict";
  const { el, $, $$, icon, hashOf } = L;
  const labels = { overview: "Overview", impact: "Review changes", audit: "Findings", map: "Repo map",
    flow: "Trace flow", inv: "Repository rules", crossrepo: "Architecture", search: "Global search", library: "Library", tracked: "Tracked" };
  const subtitles = {
    impact: "Compare branches, commits or merges. Select other repositories to check downstream effects.",
    map: "Explore endpoints, background jobs and the data they touch.",
    flow: "Follow an entrypoint or saved journey through the code.",
    inv: "Rules this repository's code already follows, found in its history, and how often each holds.",
    crossrepo: "Select repositories to see shared tables, API calls and background tasks."
  };
  const severities = { "🔴": "crit", "🟠": "high", "🟡": "med", "🟢": "low" };
  const status = { fresh: "Current", unscanned: "Not scanned", running: "Scanning…", queued: "Queued",
    missing: "Folder missing", failed: "Scan failed", stale: "Changes since scan", incomplete: "Incomplete", blocked: "Unavailable" };
  const single = ["impact", "map", "flow", "inv"];
  const active = state => ["running", "queued"].includes(state);
  const unavailable = r => ["missing", "blocked"].includes(r.state);
  const busy = r => active(r.state) || active(r.base_state);
  const priority = r => ["🔴", "🟠"].includes(r.sev);
  const button = (label, fn, cls = "", attrs = {}) => el("button", { type: "button", class: "btn " + cls,
    onclick: fn, ...attrs }, label);
  const link = (label, section, params, cls = "btn") => el("a", { href: hashOf(section, params), class: cls }, label);
  const api = (path, body) => LCJobs.request(path, { method: "POST", body: JSON.stringify(body),
    headers: { "X-Lenscheck": "1", "Content-Type": "application/json" } });
  const scope = $("#scopeSel"), alert = el("div", { class: "ws-error", role: "alert" });
  let data, timer, generation = 0, view, params, message = "", scanning = false;
  function basename(path) { return path.replace(/\/+$/, "").split("/").pop().replace(/\.git$/, ""); }
  function name(repo) {
    const others = data.repos.filter(r => basename(r.repo) === basename(repo));
    if (others.length < 2) return basename(repo);
    const chunks = repo.split("/");
    let depth = 2;
    while (depth < chunks.length && others.some(r => r.repo !== repo &&
      r.repo.split("/").slice(-depth).join("/") === chunks.slice(-depth).join("/"))) depth++;
    return chunks.slice(-depth).join("/");
  }
  const library = window.createLibrary(L, { api, name, button, dialog, link, update, navigate });
  const group = () => data.collections?.find(g => g.id === data.collection);
  const groupScope = () => group() ? "collection:" + group().id : data.scope;
  const inGroup = r => !group() || group().members.includes(r.repo);
  const selected = () => {
    const repos = data.repos.filter(inGroup);
    return data.scope || (repos.length === 1 ? repos[0].repo : "");
  };
  const inScope = row => data.repos.some(r => r.repo === row.repo && inGroup(r) && (!data.scope || data.scope === r.repo));
  const openRepos = () => data.repos.filter(r => inGroup(r) && !unavailable(r)).map(r => r.repo);
  const isRemote = repo => !!data.repos.find(r => repo === r.repo && r.remote);
  const ref = r => r.branch || (r.current ? r.current + " · working tree" : "Working tree");
  const valid = s => config.views.includes(s) && Object.hasOwn(labels, s);
  const fail = err => { alert.textContent = err.message || String(err); };
  let enabled = false;
  try { enabled = localStorage.getItem("lenscheck.assistance") === "on"; } catch (_) {}
  function preferences() {
    const d = dialog("Preferences");
    const option = el("input", { type: "checkbox", id: "aiAssistant", checked: enabled });
    option.addEventListener("change", () => {
      enabled = option.checked;
      try { localStorage.setItem("lenscheck.assistance", enabled ? "on" : "off"); } catch (_) {}
      if (view === "audit" || view === "flow" || (view === "map" && params.saved)) go(view, params);
    });
    const settings = el("div", { class: "ai-settings" });
    const reuse = el("input", { type: "checkbox", id: "incrementalAnalysis",
      checked: data.incremental_analysis === true, "aria-describedby": "reuseScope reuseWarning" });
    const done = button("Done", d.close, "pri");
    const saved = el("div", { class: "note", role: "status" });
    const error = el("div", { class: "ws-error", role: "alert" });
    reuse.addEventListener("change", async () => {
      const checked = reuse.checked;
      reuse.disabled = done.disabled = true;
      error.textContent = "";
      saved.textContent = "Saving…";
      try {
        const result = await api("api/workspace", { action: "incremental_analysis", enabled: checked });
        data.incremental_analysis = reuse.checked = result.incremental_analysis === true;
        saved.textContent = reuse.checked ? "On for future local maps." : "Off. The next map refresh will run a full analysis.";
      } catch (err) {
        reuse.checked = !checked;
        saved.textContent = "";
        error.textContent = "Could not save incremental analysis. " + err.message;
      } finally {
        reuse.disabled = done.disabled = false;
      }
    });
    // One mode for every scan and review here; a connected team policy still decides for the repos it names.
    const mode = el("select", { class: "inp", id: "reviewMode", "aria-describedby": "modeHelp" },
      [["strict", "Strict"], ["balanced", "Balanced"], ["quiet", "Quiet"]].map(([v, t]) =>
        el("option", { value: v, selected: (data.review_mode || "balanced") === v }, t)));
    const modeSaved = el("div", { class: "note", role: "status" });
    mode.addEventListener("change", async () => {
      mode.disabled = true;
      modeSaved.textContent = "Saving…";
      try {
        await api("api/workspace", { action: "review_mode", mode: mode.value });
        data.review_mode = mode.value;
        modeSaved.replaceChildren("Saved. Scans and reviews use it from now on. ",
          button("Scan all now", () => { d.close(); scan(data.repos); }, "ghost"));
      } catch (err) {
        mode.value = data.review_mode || "balanced";
        modeSaved.textContent = "Could not save the mode. " + err.message;
      } finally { mode.disabled = false; }
    });
    d.body.append(
      el("label", { class: "ai-enable", for: "reviewMode" }, "Mode"), mode,
      el("p", { class: "note", id: "modeHelp" }, "Strict: an unknown login is Critical and a review lists everything. " +
        "Balanced: an unknown login is High, “verify”. Quiet: a review shows only Critical and High and folds the " +
        "“verify login” ones; Critical and High are never hidden." + (data.policy_connected ?
          " Your team policy (LENSCHECK_POLICY) decides for the repos it names a mode for." : "")),
      modeSaved,
      el("label", { class: "ai-enable" }, reuse, "Incremental analysis", el("span", { class: "chip lock" }, "Beta")),
      el("p", { class: "note", id: "reuseScope" }, "Reuse unchanged endpoints when mapping local files. Findings, reviews and branch scans still run in full."),
      el("div", { class: "callout", id: "reuseWarning" }, el("div", null,
        el("strong", null, "A missed dependency can hide a Critical or High finding. "),
        "Some scans may also be slower. For a full check, turn this off and refresh Repo map.")),
      saved, error,
      el("label", { class: "ai-enable" }, option, "AI Assistant"),
      el("p", { class: "note" }, "Ask about current Critical and High findings, trace steps and changes between saved APIs."),
      settings, el("div", { class: "acts" }, button("Toggle theme", () => $("#themeBtn").click()), done));
    window.agentPreferences(settings);
  }
  function reportIssue() {
    const d = dialog("Report an issue");
    const project = "https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer";
    const email = "ankushsinghgandhi@gmail.com";
    const draft = ["What happened", "", "Steps to reproduce", "", "Expected result", "", "Lenscheck version and OS", ""].join("\r\n");
    const mailto = "mailto:" + email + "?subject=Lenscheck%20desktop%20issue&body=" + encodeURIComponent(draft);
    const status = el("div", { class: "note", role: "status" });
    const copy = button("Copy email", async () => {
      try {
        await navigator.clipboard.writeText(email);
        status.textContent = "Email address copied.";
      } catch (_) {
        status.textContent = "Select the email address above to copy it manually.";
      }
    });
    const choice = (href, symbol, title, detail) => el("a", { href, class: "report-choice", rel: "noreferrer" },
      icon(symbol), el("span", null, el("strong", null, title), el("span", { class: "note" }, detail)));
    d.body.append(
      el("p", { class: "note" }, "Choose where to write your report. Lenscheck attaches no code, repository paths or scan results."),
      choice(project + "/issues/new/choose", "report", "Create a GitHub issue",
        "Public · Choose a bug, an incorrect finding or a feature request."),
      choice(mailto, "mail", "Email the maintainer", "Open a draft in your email app."),
      el("div", { class: "report-email" }, el("span", null, email), copy), status,
      el("p", { class: "note" }, "Remove secrets and private code before sharing. For a security issue, ",
        el("a", { href: project + "/security/advisories/new", rel: "noreferrer" }, "report it privately on GitHub"), "."),
      el("div", { class: "acts" }, button("Close", d.close)));
  }
  // Keep layout preferences local to this window's browser profile.
  function layout(key, defaults) {
    const id = "lenscheck.layout." + key;
    let sizes = defaults;
    try {
      const saved = JSON.parse(localStorage.getItem(id));
      if (Array.isArray(saved) && saved.length === defaults.length &&
          saved.every(n => Number.isFinite(n) && n > 0)) sizes = saved;
    } catch (_) {}
    return {
      sizes,
      save(value) {
        try { localStorage.setItem(id, JSON.stringify(value)); } catch (_) {}
      }
    };
  }

  function separator(label, measure, reset) {
    const handle = el("div", { class: "ws-divider", role: "separator", tabindex: 0,
      "aria-label": label, "aria-orientation": "vertical",
      title: label + " · Drag or use arrow keys. Double-click or press Enter to reset." });
    function sync() {
      if (!handle.offsetWidth) return;
      const { min, max, width } = measure();
      handle.setAttribute("aria-valuemin", Math.round(min));
      handle.setAttribute("aria-valuemax", Math.round(max));
      handle.setAttribute("aria-valuenow", Math.round(width));
      handle.setAttribute("aria-valuetext", Math.round(width) + " pixels");
    }
    function move(start, delta) {
      start.apply(Math.max(start.min, Math.min(start.max, start.width + delta)));
      sync();
    }
    let drag;
    handle.onpointerdown = e => {
      if (!e.isPrimary || e.button !== 0) return;
      handle.setPointerCapture(e.pointerId);
      drag = { id: e.pointerId, x: e.clientX, start: measure() };
      handle.classList.add("dragging");
    };
    handle.onpointermove = e => {
      if (drag?.id === e.pointerId) move(drag.start, e.clientX - drag.x);
    };
    handle.onlostpointercapture = () => { drag = null; handle.classList.remove("dragging"); };
    handle.ondblclick = () => { reset(); sync(); };
    handle.onkeydown = e => {
      const delta = { ArrowLeft: -12, ArrowRight: 12, Home: -Infinity, End: Infinity }[e.key];
      if (e.key === "Enter") reset();
      else if (typeof delta === "number") move(measure(), delta);
      else return;
      e.preventDefault();
      sync();
    };
    handle.onfocus = sync;
    return { handle, sync };
  }

  function resizeSidebar() {
    const shell = $(".shell"), pref = layout("sidebar", [220]);
    const min = 200, max = 344;
    function apply(width) {
      shell.style.setProperty("--sidebar-width", width + "px");
      pref.save([width]);
    }
    const { handle, sync } = separator("Resize navigation", () => ({
      min, max, width: $("#sections").getBoundingClientRect().width, apply
    }), () => apply(220));
    handle.setAttribute("aria-controls", "sections");
    $("#sections").after(handle);
    apply(Math.min(max, Math.max(min, pref.sizes[0])));
    new ResizeObserver(sync).observe(handle);
  }

  // A menu of secondary actions behind one button. Items stay in the DOM while closed, so the keyboard reaches them
  // the same way every time; one document listener closes any open menu on an outside click.
  function menuKeys(menu, close, toggle) {
    menu.addEventListener("keydown", e => {
      const items = $$(".menu-item", menu), at = items.indexOf(document.activeElement);
      if (e.key === "Escape") { close(); toggle.focus(); }
      else if (e.key === "ArrowDown" || e.key === "ArrowUp") items[(at + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length].focus();
      else return;
      e.preventDefault();
    });
    // Tab past the last item (or click elsewhere) closes it, like a native menu
    menu.addEventListener("focusout", e => { if (!menu.contains(e.relatedTarget) && e.relatedTarget !== toggle) close(); });
  }
  function moreMenu(label, items, cls = "") {
    const menu = el("div", { class: "menu", role: "menu", "aria-label": label, hidden: true });
    const toggle = el("button", { class: "iconbtn more " + cls, type: "button", "aria-label": label, title: label,
      "aria-haspopup": "menu", "aria-expanded": "false", onclick: () => (menu.hidden ? open() : close()) },
      el("span", { "aria-hidden": "true" }, "⋯"));
    for (const item of items.filter(Boolean)) {
      const [text, run, attrs = {}] = item;
      menu.append(el("button", { class: "menu-item", type: "button", role: "menuitem", ...attrs,
        onclick: () => { close(); run(); } }, text));
    }
    function open() {
      $$(".menu:not([hidden])").forEach(m => m.closeMenu?.());
      menu.hidden = false;
      toggle.setAttribute("aria-expanded", "true");
      $(".menu-item", menu)?.focus();
    }
    function close() {
      menu.hidden = true;
      toggle.setAttribute("aria-expanded", "false");
    }
    menu.closeMenu = close;
    menuKeys(menu, close, toggle);
    return el("span", { class: "more-wrap" }, toggle, menu);
  }
  document.addEventListener("click", e => {
    $$(".menu:not([hidden])").forEach(m => { if (!m.parentElement.contains(e.target)) m.closeMenu?.(); });
  });

  // Scan activity, preferences and help belong to the app, not to a section: they sit by the theme switch.
  function topActions() {
    const activity = el("button", { class: "iconbtn", id: "activityBtn", type: "button", title: "Scan activity",
      "aria-label": "Scan activity", onclick: () => navigate("library", { tab: "runs" }) },
      icon("history"), el("span", { class: "badge", hidden: true }));
    const prefs = el("button", { class: "iconbtn", id: "preferences", type: "button", title: "Preferences",
      "aria-label": "Preferences", onclick: preferences }, icon("settings"));
    const report = el("button", { class: "menu-item", id: "reportIssue", type: "button", role: "menuitem",
      onclick: () => { close(); reportIssue(); } }, icon("report"), "Report an issue");
    const keys = $("#keysBtn"), about = $("#aboutBtn");
    for (const item of [keys, about]) {
      item.className = "menu-item";
      item.setAttribute("role", "menuitem");
      item.addEventListener("click", () => close());
      $(".lbl", item)?.replaceWith($(".lbl", item).textContent);
    }
    const menu = el("div", { class: "menu", id: "helpMenu", role: "menu", "aria-label": "Help", hidden: true },
      keys, report, about);
    const help = el("button", { class: "iconbtn", id: "helpBtn", type: "button", title: "Help", "aria-label": "Help",
      "aria-haspopup": "menu", "aria-controls": "helpMenu", "aria-expanded": "false",
      onclick: () => (menu.hidden ? open() : close()) }, el("span", { class: "q", "aria-hidden": "true" }, "?"));
    function open() {
      menu.hidden = false;
      help.setAttribute("aria-expanded", "true");
      $(".menu-item", menu).focus();
    }
    function close() {
      if (menu.hidden) return;
      menu.hidden = true;
      help.setAttribute("aria-expanded", "false");
    }
    menu.closeMenu = close;
    menuKeys(menu, close, help);
    const wrap = el("div", { class: "help-wrap" }, help, menu);
    $("#themeBtn").before(activity, prefs, wrap);
    $("#appActions")?.remove();
    $("#hostActions")?.remove();   // the team dashboard's alerts, settings and help
  }

  function setup() {
    // A resumed laptop can wake with a suspended poll or an out-of-date working tree.
    window.addEventListener("focus", () => {
      if (view === "overview" && !$("dialog[open]") && !scanning && data?.repos.length) refresh();
    });
    $("#orgName").textContent = "Local";
    $(".top").setAttribute("aria-label", "Workspace controls");
    $("#dataStatus").replaceWith(alert);
    const nav = $("#sections");
    const buttons = [];
    function destination(key, label, symbol, tab) {
      buttons.push(el("button", { class: "nav-item", type: "button", "data-s": key, "data-tab": tab,
        onclick: () => navigate(key, tab ? { tab } : {}) }, icon(symbol), el("span", { class: "lbl" }, label)));
    }
    function view(key) {
      // crossrepo: the team dashboard's Architecture item, which opens on Shared tables there
      const b = $('.nav-item[data-s="' + key + '"]') || (key === "crossrepo" ? $(".nav-item[data-arch]") : null);
      b.dataset.s = key;
      b.hidden = false;
      $(".lbl", b).textContent = labels[key];
      buttons.push(b);
      if (subtitles[key]) {
        $("#h-" + key).textContent = labels[key];
        $("#s-" + key + " .head p").textContent = subtitles[key];
      }
    }
    // One home per job: what needs me, the code itself, and what I kept. Search and scan activity live in the top bar.
    function navGroup(title, fill) {
      const at = buttons.length;
      buttons.push(el("div", { class: "grp" }, title));
      fill();
      if (buttons.length === at + 1) buttons.pop();
    }
    for (const key of ["library", "search"]) {
      if (valid(key)) $("#main").append(el("section", { id: "s-" + key, hidden: true, "aria-label": labels[key] }));
    }
    navGroup("Workspace", () => ["overview", "impact", "audit"].filter(valid).forEach(view));
    navGroup("Code", () => ["map", "flow", "crossrepo", "inv"].filter(valid).forEach(view));
    if (valid("library")) navGroup("Saved", () => {
      destination("library", "Saved APIs", "folder", "saved");
      destination("library", "Saved traces", "flow", "traces");
      destination("library", "Notes", "notes", "notes");
    });
    topActions();                     // before the sidebar is replaced: it moves the help items out of it
    nav.replaceChildren(...buttons);
    resizeSidebar();
    // Preserve the established Ctrl+1…9 assignments when adding library shortcuts.
    config.views.slice(0, 9).forEach((key, i) => {
      const b = key === "library" ? $('[data-tab="saved"]', nav) : $('[data-s="' + key + '"]', nav);
      if (b) {
        b.dataset.shortcut = "Ctrl+" + (i + 1);
        b.setAttribute("aria-keyshortcuts", "Control+" + (i + 1));
      }
    });
    $$("#main > section").filter(s => !valid(s.id.slice(2))).forEach(s => s.remove());
    $$("#s-inv > .card:not(#invRoot), #s-inv > .filters").forEach(n => n.remove());
    $("#s-overview").replaceChildren();
    for (const key of ["audit", "tracked"]) {
      const head = $("#s-" + key + " .head");
      head.replaceChildren(el("h1", { id: "h-" + key }, "Findings"));
      head.after(el("div", { class: "ws-tabs" }, link("All findings", "audit", {}, ""),
        link("Tracked by me", "tracked", {}, "")));
    }
    scope.addEventListener("change", () => {
      if (scope.value === "manage") {
        scope.value = groupScope();
        library.collections(data, group());
      } else if (scope.value.startsWith("collection:")) {
        update({ action: "select_collection", id: scope.value.slice(11) }, view).catch(fail);
      } else select(scope.value);
    });
    scope.after(button([icon("folder"), "Add repo"], () => add(), "", { id: "addRepo" }));
    document.documentElement.classList.add("workspace-ready");
  }

  function toolbar() {
    scope.replaceChildren(el("option", { value: "" }, "All repos (" + data.repos.length + ")"),
      ...data.repos.map(r => el("option", { value: r.repo }, name(r.repo) + (r.branch || r.current ? " · " + (r.branch || r.current) : ""))));
    for (const g of data.collections || []) scope.append(el("option", { value: "collection:" + g.id },
      g.name + " (" + g.members.length + ")"));
    scope.append(el("option", { value: "manage" }, "Manage collections…"));
    scope.hidden = !data.repos.length;
    scope.value = groupScope() || "";
    scope.title = group()?.name || data.scope || "All open repositories";
    $("#addRepo").hidden = !data.repos.length;
    const running = data.repos.filter(busy).length, badge = $("#activityBtn .badge");
    if (badge) {
      badge.hidden = !running;
      badge.textContent = running || "";
      $("#activityBtn").setAttribute("aria-label", running ? "Scan activity, " + running + " running" : "Scan activity");
    }
  }

  async function load() {
    const id = ++generation;
    clearTimeout(timer);
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 30000);
    let result;
    try { result = await LCJobs.request("api/workspace", { signal: controller.signal, cache: "no-store" }); }
    finally { clearTimeout(timeout); }
    if (id !== generation) return false;
    if (!data) setup();
    data = result;
    for (const [repo, tab] of maps) {
      const entry = data.repos.find(r => r.repo === repo);
      if (!entry || entry.branch !== tab.defaultBranch) maps.delete(repo);
    }
    toolbar();
    return true;
  }
  function navigate(section, p = {}) {
    const hash = hashOf(section, p);
    if (location.hash === hash) go(section, p);
    else location.hash = hash;
  }
  async function update(body, next = "overview") {
    await api("api/workspace", body);
    if (await load()) navigate(next);
  }
  function select(repo, next = view) {
    update({ action: "scope", repo }, next).catch(fail);
  }

  function dialog(title) {
    const d = el("dialog", { class: "lc", "aria-label": title });
    const body = el("div", { class: "dlg" }, el("h2", null, title));
    d.append(body); document.body.append(d);
    d.addEventListener("close", () => d.remove(), { once: true });
    d.showModal();
    return { body, close: () => d.close() };
  }

  function addForm(close, previous) {
    const error = el("div", { class: "ws-error", role: "alert" });
    const path = el("input", { class: "inp", placeholder: "Repository path or Git URL", "aria-label": "Repository path or Git URL",
      autocomplete: "off", spellcheck: "false" });
    async function submit(value) {
      if (!value.trim()) { path.focus(); return; }
      try {
        await update(previous ? { action: "reconnect", repo: previous, path: value } : { action: "add", repo: value });
        if (close) close();
      } catch (e) { error.textContent = e.message; }
    }
    const browse = button([icon("folder"), "Choose repo"], async () => {
      browse.disabled = true;
      try {
        const d = await api("api/repos/pick", {});
        if (d.repo && path.isConnected) await submit(d.repo);
      } catch (e) { error.textContent = e.message; }
      finally { browse.disabled = false; }
    }, "pri");
    const form = el("form", { class: "ws-add", onsubmit: e => { e.preventDefault(); submit(path.value); } },
      config.folder_picker ? browse : null, path,
      el("button", { type: "submit", class: "btn" + (config.folder_picker ? "" : " pri") }, previous ? "Reconnect" : "Add repo"));
    return el("div", null, form, error);
  }
  function add(previous) {
    const d = dialog(previous ? "Reconnect " + name(previous) : "Add a repository");
    d.body.append(el("p", { class: "note" }, previous ?
      "Choose the new location of this checkout. Saved APIs, notes, traces, tracked findings and scan history will follow it." :
      "Choose the folder containing .git, or paste a path or Git URL."),
      addForm(d.close, previous), el("div", { class: "acts" }, button("Cancel", d.close)));
    $("input", d.body).focus();
  }

  // Files Python cannot parse leave every scan incomplete. Skipping them is the repo config's job, so it is written
  // there, said before it is written, and undone from the repo's ⋯ menu.
  function skipFiles(r) {
    const files = r.unread, one = files.length === 1;
    const d = dialog("Skip " + (one ? "this file" : files.length + " files") + " in " + name(r.repo) + "?");
    const error = el("div", { class: "ws-error", role: "alert" });
    d.body.append(el("p", null, "Lenscheck stops reading " + (one ? "it" : "them") + ". An endpoint whose code is " +
      "there shows an unknown login, never a safe one, and every scan says how many files it skipped."),
      el("ul", { class: "ws-paths" }, files.map(p => el("li", null, el("code", null, p)))),
      el("p", { class: "note" }, "Adds them to ignore_paths in .lenscheck/config.json in this checkout. Commit that " +
        "file to share it with your team, or add .lenscheck/ to .git/info/exclude to keep it on this computer."),
      error, el("div", { class: "acts" }, button("Cancel", d.close), button("Skip and scan", async () => {
        try {
          await api("api/workspace", { action: "ignore", repo: r.repo, add: files });
          d.close();
          await scan([r]);
        } catch (e) { error.textContent = e.message; }
      }, "pri")));
  }
  function skippedFiles(r) {
    const d = dialog("Skipped files in " + name(r.repo));
    const error = el("div", { class: "ws-error", role: "alert" }), list = el("ul", { class: "ws-paths" });
    let paths = r.ignore_paths, changed = false;
    const draw = () => list.replaceChildren(...paths.map(p => el("li", null, el("code", null, p),
      button("Stop skipping", async () => {
        try {
          await api("api/workspace", { action: "ignore", repo: r.repo, remove: [p] });
          paths = paths.filter(x => x !== p); changed = true; draw();
        } catch (e) { error.textContent = e.message; }
      }, "ghost"))));
    draw();
    d.body.append(el("p", { class: "note" }, "From ignore_paths in this checkout's .lenscheck/config.json."), list,
      error, el("div", { class: "acts" }, button("Done", () => { d.close(); if (changed) scan([r]); }, "pri")));
  }

  async function settings(r) {
    const d = dialog(name(r.repo));
    const fields = el("div", { class: "ws-form" });
    const error = el("div", { class: "ws-error", role: "alert" });
    const save = button("Save", async () => {
      try {
        await update({ action: "refs", repo: r.repo, branch: branch.value, base: base.value });
        d.close();
      } catch (e) { error.textContent = e.message; }
    }, "pri");
    const remove = button("Remove from workspace", async () => {
      try { await update({ action: "remove", repo: r.repo }); d.close(); }
      catch (e) { error.textContent = e.message; }
    }, "ghost");
    d.body.append(el("p", { class: "note mono", style: "overflow-wrap:anywhere" }, r.repo), fields, error,
      el("p", { class: "note" }, "These choices never switch branches or delete files."),
      el("div", { class: "acts" }, remove, button("Cancel", d.close), save));
    save.disabled = true;
    if (unavailable(r)) { save.hidden = true; return; }
    const result = await L.refsOf(r.repo);
    const pick = (value, none) => el("select", { class: "inp" }, el("option", { value: "" }, none),
      [...new Set([value, ...result.branches].filter(Boolean))].map(b => el("option", { value: b, selected: b === value }, b)));
    const branch = pick(r.branch, "Working tree"), base = pick(r.base, "No comparison");
    fields.append(el("label", null, "Scan", branch), el("label", null, "Compare with", base));
    if (!result.cloned) fields.append(el("p", { class: "note" }, "Scan once to load branches."));
    save.disabled = false;
  }

  async function scan(repos) {
    if (scanning) return;
    scanning = true;
    message = "";
    const errors = [];
    try {
      try { await load(); } catch (_) {}
      if (data) repos = repos.map(r => data.repos.find(x => x.repo === r.repo)).filter(Boolean);
      for (const r of repos.filter(r => !unavailable(r) && !busy(r))) {
        if (r.watching) {
          try {
            const response = await LCJobs.post({ kind: "map", repo: r.repo, branch: r.branch || "" });
            const note = response.jobs[0].note;
            if (note && note !== "running") errors.push(name(r.repo) + " — " +
              (note === "throttled" ? "Recently scanned. Retry in a minute." : note));
          } catch (e) { errors.push(name(r.repo) + " — " + e.message); }
        }
        for (const branch of new Set([r.branch || "", ...(r.base ? [r.base] : [])])) {
          try {
            const response = await LCJobs.post({ kind: "audit", repo: r.repo, branch });
            const note = response.jobs[0].note;
            if (note && note !== "running") errors.push(name(r.repo) + " — " +
              (note === "throttled" ? "Recently scanned. Retry in a minute." : note));
          } catch (e) { errors.push(name(r.repo) + " — " + e.message); }
        }
      }
    } finally {
      scanning = false;
      message = errors.join(" ");
      refresh();
    }
  }
  async function refresh() {
    if (!["overview", "audit"].includes(view)) return;
    try {
      if (await load() && ["overview", "audit"].includes(view)) go(view, params);
    } catch (e) {
      fail(e);
      if (data.repos.some(busy)) timer = setTimeout(refresh, 2500);
    }
  }

  function refreshOnReturn() {
    const id = generation;
    setTimeout(() => { if (view === "overview" && generation === id) refresh(); }, 80);
  }

  // Keep small UI snapshots per open repository. The job store owns the actual
  // report, including its freshness and any refresh currently in progress.
  const maps = new Map();
  let lastMap, focusTab = false;
  function repoTabs(activeRepo, saved) {
    const repos = openRepos();
    if (activeRepo && !repos.includes(activeRepo)) repos.unshift(activeRepo);
    if (activeRepo && repos.length < 2) return null;
    const tabs = el("nav", { class: "ws-repo-tabs", "aria-label": "Repository maps" });
    for (const repo of repos) {
      const active = repo === activeRepo;
      tabs.append(el("a", { href: hashOf("map", { repo, saved: saved ? "1" : null }),
        "aria-current": active && "page", title: repo, onclick: event => {
          if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
          if (active) event.preventDefault();
          else focusTab = true;
        } }, icon("repos"), el("span", null, name(repo))));
    }
    tabs.onkeydown = event => {
      const links = [...tabs.children], i = links.indexOf(event.target);
      const next = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: links.length - 1 }[event.key];
      if (typeof next !== "number") return;
      event.preventDefault();
      links[(next + links.length) % links.length].focus();
    };
    requestAnimationFrame(() => {
      const current = $("[aria-current]", tabs);
      if (!tabs.isConnected || !current) return;
      tabs.scrollLeft = Math.max(0, current.offsetLeft - (tabs.clientWidth - current.offsetWidth) / 2);
      if (focusTab) current.focus({ preventScroll: true });
      focusTab = false;
    });
    return tabs;
  }

  // Each browser history entry gets its own view state. A new metric click can have
  // exactly the same URL as an earlier filtered list without inheriting its search.
  const positions = new Map();
  let entryId = null, nextId = 0;
  function remember(address) {
    if (!view || !address || address === location.hash) return;
    positions.delete(entryId);
    const state = window.LCViews[view]?.capture?.();
    const snapshot = { top: $("#main").scrollTop, scope: groupScope(),
      search: view === "audit" ? params.search : "", state };
    positions.set(entryId, snapshot);
    if (view === "map" && state && !state.saved) {
      const entry = data.repos.find(r => r.repo === state.repo);
      if (entry) {
        maps.set(state.repo, { ...snapshot, defaultBranch: entry.branch });
        lastMap = state.repo;
      }
    }
    if (positions.size > 32) positions.delete(positions.keys().next().value);
  }
  let back;
  function restored() {
    if (!back) return;
    const current = back;
    requestAnimationFrame(() => {
      if (current === back) $("#main").scrollTop = current.top;
    });
  }

  function enter(section, p) {
    entryId = history.state?.lenscheckView;
    back = positions.get(entryId);
    if (!back) {
      entryId = ++nextId;
      history.replaceState({ ...history.state, lenscheckView: entryId }, "");
    }
    if (back?.scope !== groupScope()) back = null;
    if (section === "audit" && back?.search) p = { ...p, search: back.search };
    clearTimeout(timer);
    if (section === "overview" && view && view !== "overview") refreshOnReturn();
    $("#assistPanel")?.close();
    view = section;
    params = { ...p };
    delete params.explain;
    if (single.includes(view)) {
      const resume = view === "map" && maps.has(lastMap) && openRepos().includes(lastMap);
      const repo = params.repo || selected() || (resume ? lastMap : "");
      const entry = data.repos.find(r => r.repo === repo);
      if (entry && (!unavailable(entry) || (view === "map" && params.saved === "1"))) {
        if (view === "map") {
          if (params.working === "1") params.branch = "";
          const tab = maps.get(repo);
          // Explicit drill-downs and browser history take priority over tab state.
          if (!back && tab && !params.saved && !params.q &&
              (params.branch == null || params.branch === tab.state.branch)) {
            back = tab;
            params.branch = tab.state.branch;
            params.q = tab.state.q;
          }
        }
        if (view === "map" || view === "flow") params.branch = params.branch ?? entry.branch;
        params.repo = repo;
        scope.value = repo;
        scope.title = repo;
        if (view === "impact" && params.pr && !entry.remote) {
          delete params.pr;
          message = "PR review needs a GitHub URL. You can compare local branches here.";
        }
      } else {
        params = {};
        if (repo) message = "Add or reconnect the repository before opening this report.";
      }
    } else { scope.value = groupScope(); scope.title = group()?.name || data.scope || "All open repositories"; }
    return params;
  }

  function render(section, p) {
    alert.textContent = message; message = "";
    const host = $("#s-" + section);
    $$(".ws-fallback").forEach(n => n.remove());
    $$("#main > section > .ws-suspended").forEach(n => n.classList.remove("ws-suspended"));
    if (section === "library" || section === "search") {
      const holder = el("div");
      host.replaceChildren(holder);
      load().then(ok => {
        if (ok && holder.isConnected && view === section)
          return library.render(holder, data.repos.filter(r => inScope(r) && r.state !== "blocked"), p, section === "search")
            .then(() => { if (holder.isConnected && view === section) restored(); });
      }).catch(fail);
      return false;
    }
    if (section === "overview" && !data.repos.length) {
      host.replaceChildren(el("div", { class: "ws-empty" }, icon("folder"), el("h1", { id: "h-overview" }, "Open a repository"),
        el("p", null, "Review changes and track findings across your local projects. Add another repository at any time."),
        addForm()));
      return false;
    }
    if (single.includes(section) && !p.repo) {
      [...host.children].filter(n => !n.classList.contains("head")).forEach(n => n.classList.add("ws-suspended"));
      if (section === "map" && openRepos().length) {
        host.append(el("div", { class: "ws-fallback" }, repoTabs(), el("p", { class: "note" },
          "Choose a repository to open its map. The first visit runs an analysis if no map is saved.")));
        return false;
      }
      host.append(el("div", { class: "card ws-fallback" }, el("h2", null, "Choose a repository"),
        el("div", { class: "ws-choice" }, openRepos().map(repo => button([icon("repos"), name(repo)], () => select(repo), "", { title: repo })),
          button([icon("folder"), "Add repo"], () => add()))));
      return false;
    }
    if (section === "tracked" || section === "audit") {
      $$(".ws-tabs a", host).forEach(a => {
        if (a.hash === "#" + section) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
      });
    }
    if (section === "overview" || section === "audit") {
      const repos = data.repos.filter(inScope), current = repos.filter(r => r.state === "fresh");
      const rows = current.flatMap(r => r.rows);
      const problems = rows.filter(f => priority(f) && !f.accepted).sort((a, b) =>
        (a.sev === b.sev ? Number(!!b.new) - Number(!!a.new) : a.sev === "🔴" ? -1 : 1));
      if (section === "overview") overview(host, repos, current, problems);
      else findings($("#auditRoot"), repos, rows, problems, p);
      restored();
      if (repos.some(busy)) timer = setTimeout(refresh, 750);
      return false;
    }
    return true;
  }

  function overview(host, repos, current, problems) {
    const open = data.tracked.filter(t => inScope(t) && t.status === "open");
    const available = repos.filter(r => !unavailable(r) && !busy(r));
    const count = severity => current.length ? problems.filter(f => f.sev === severity).length : "—";
    const comparable = current.filter(r => r.base && r.base_state === "fresh");
    const coverage = current.length + " of " + repos.length + (repos.length === 1 ? " repository current" : " repositories current");
    const scanLabel = repos.length === 1 ? "Scan repo" : group() ? "Scan collection" : "Scan all";
    function reviewScan() {
      if (repos.length === 1) return scan(repos);
      const d = dialog("Scan " + (group()?.name || "open repositories"));
      d.body.append(noteList(), el("div", { class: "acts" }, button("Cancel", d.close),
        button("Scan selected", () => { d.close(); scan(available); }, "pri")));
      function noteList() { return el("ul", null, available.map(r => el("li", null, name(r.repo), " · ", ref(r)))); }
    }
    const latest = current.map(r => r.computed_at).filter(Boolean).sort().pop();
    const summary = [repos.length + (repos.length === 1 ? " repository" : " repositories"),
      current.length === repos.length ? (repos.length === 1 ? "current" : "all current") : coverage,
      latest ? "last scan " + L.ago(latest) : null, repos.some(busy) ? "scanning…" : null].filter(Boolean).join(" · ");
    const title = el("div", { class: "head" }, el("div", null, el("h1", { id: "h-overview" }, "Overview"),
      el("p", { role: "status" }, summary)),
      el("div", { class: "ws-actions" }, el("button", { class: "iconbtn", type: "button", title: "Reload",
        "aria-label": "Reload", onclick: refresh }, icon("refresh")),
        button(scanLabel, reviewScan, "pri", { disabled: !available.length })));
    // One instrument, not four cards: the joins are hairlines, and a colour appears only when there is something to see.
    const metric = (label, symbol, n, note, section, args) => button([
      el("span", { class: "label" }, icon(symbol), label),
      el("span", { class: "val" + (n === "—" ? " empty" : n > 0 ? " positive" : "") }, String(n)),
      el("span", { class: "note" }, note)], () => navigate(section, args), "tile ws-action" + (n > 0 ? " hot" : ""),
      { "data-metric": symbol });
    const spread = severity => {
      const n = current.filter(r => r.rows.some(f => f.sev === severity && !f.accepted)).length;
      return n ? "in " + n + (n === 1 ? " repository" : " repositories") : "none in current scans";
    };
    const unscanned = "No current scan";
    const cards = el("div", { class: "tiles ws-tiles", role: "group", "aria-label": "Summary" },
      metric("Critical", "critical", count("🔴"), current.length ? spread("🔴") : unscanned, "audit", { severity: "crit" }),
      metric("High", "high", count("🟠"), current.length ? spread("🟠") : unscanned, "audit", { severity: "high" }),
      metric("Changed vs base", "impact", comparable.length ? problems.filter(f => f.new).length : "—",
        comparable.length ? "compared in " + comparable.length + " of " + repos.length : "Set a base branch",
        "audit", { filter: "new" }),
      metric("Tracked", "track", open.length, open.length ? "awaiting a recheck" : "None open", "tracked"));
    // The same route and reason in several checkouts is one thing to look at, with every repository it reaches.
    const groups = new Map();
    for (const f of problems) {
      const key = [f.sev, f.rule || f.route || f.handler, f.why].join("\u0000");
      const g = groups.get(key) || groups.set(key, { f, repos: [], fresh: false }).get(key);
      if (!g.repos.includes(f.repo)) g.repos.push(f.repo);
      g.fresh = g.fresh || !!f.new;
    }
    const queue = [...groups.values()].slice(0, 6).map(({ f, repos: where, fresh }) => link([L.sevBadge(severities[f.sev]),
      el("span", { class: "detail" }, el("strong", null, f.rule || f.route || f.handler),
        f.why ? el("span", { class: "rmeta why" }, f.why) : null,
        el("span", { class: "rmeta" }, where.map(name).join(", "), where.length === 1 && f.loc ? " · " + f.loc : "")),
      fresh ? el("span", { class: "chip acc" }, "New") : null],
      "audit", { finding: String(problems.indexOf(f)), sha: f.sha, repo: f.repo, route: f.route }, "ws-item"));
    const attention = el("section", { class: "card ws-attention" },
      el("div", { class: "ch" }, el("h2", null, "Needs attention"),
        problems.length ? link("View all " + problems.length, "audit", {}, "") : null),
      queue.length ? el("div", { class: "ws-list" }, queue) : el("p", { class: "note" }, current.length ?
        "No Critical or High findings in current scans." : "Scan a repository to see Critical and High findings here."));
    host.replaceChildren(title, cards,
      el("div", { class: "ws-cols" }, attention, el("div", { class: "ws-side" }, repoTable(repos), watchedPanel(repos))),
      el("p", { class: "note ws-foot" }, link("Accepted exceptions", "audit", { filter: "accepted" }, ""), " · ",
        link("Unknowns", "audit", { filter: "unknown" }, ""),
        data.policy_note ? el("span", { class: "ws-flag" }, data.policy_note) : null));
  }

  function watchedPanel(repos) {
    const w = data.watched || { count: 0, changes: [], recheck: [], map_needed: [] };
    const changes = (w.changes || []).filter(inScope);
    const recheck = (w.recheck || []).filter(inScope);
    const mapNeeded = (w.map_needed || []).filter(inScope);
    const watching = repos.reduce((n, r) => n + (r.watching || 0), 0);
    const row = (r, note) => link([
      r.sev_after ? L.sevBadge(severities[r.sev_after]) : el("span", { class: "chip" }, "Removed"),
      el("span", { class: "detail" }, el("strong", null, r.route),
        el("span", { class: "rmeta" }, name(r.repo), " · ", r.branch || "Working tree", " · ", note),
        el("span", { class: "rmeta" }, L.ago(r.observed_at))),
      "→"
    ], "map", { repo: r.repo, saved: "1", id: r.id, compare: "1" }, "ws-item");
    const panel = el("section", { class: "card", "data-watched": "" },
      el("div", { class: "ch" }, el("h2", null, "Watched changes ",
        el("span", { class: "chip acc", "data-count": "" }, String(changes.length + recheck.length)))));
    if (changes.length) panel.append(el("div", { class: "ws-list" },
      changes.slice(0, 5).map(r => row(r, (r.categories || []).join(", ") || r.reason))));
    if (recheck.length) panel.append(el("p", { class: "ws-sub" }, "Needs a recheck"),
      el("div", { class: "ws-list" }, recheck.slice(0, 5).map(r => row(r, r.reason))));
    if (mapNeeded.length) panel.append(el("p", { class: "note" },
      mapNeeded.length + " watched API(s) need a map. Scan to check them."));
    if (w.error) panel.append(el("p", { class: "note" }, w.error));
    else if (!watching) panel.append(el("p", { class: "note" }, "No watched APIs. Open Saved APIs and choose Watch changes."));
    else if (!changes.length && !recheck.length && !mapNeeded.length) panel.append(el("p", { class: "note" },
      "No changes in watched APIs since your last review."));
    return panel;
  }

  function repoTable(repos) {
    const table = el("table", { class: "t" }, el("thead", null, el("tr", null,
      el("th", { scope: "col" }, "Repository"), el("th", { scope: "col", class: "num" }, "Critical"),
      el("th", { scope: "col", class: "num" }, "High"), el("th", { scope: "col" }, el("span", { class: "sr" }, "Actions")))));
    const body = el("tbody");
    for (const r of repos) {
      function count(sev) {
        const n = r.sha && r.state === "fresh" ? r.rows.filter(f => !f.accepted && f.sev === sev).length : "—";
        return el("td", { class: "num", "data-severity": n > 0 && severities[sev] }, String(n));
      }
      const badge = r.state === "fresh" ? "ok" : busy(r) ? "gf run" : ["unscanned", "stale"].includes(r.state) ? "none" : "new";
      const label = name(r.repo);
      // The row says which checkout, which code and how fresh; everything that opens another page sits behind ⋯.
      const more = moreMenu("More for " + label, [
        ["Open repo map", () => navigate("map", { repo: r.repo })],
        ["Saved APIs", () => navigate("map", { repo: r.repo, saved: "1" })],
        valid("inv") ? ["Repository rules", () => navigate("inv", { repo: r.repo })] : null,
        r.sha && r.state !== "fresh" ? ["Last report", () => navigate("audit", { last: r.repo })] : null,
        (r.ignore_paths || []).length ? ["Skipped files…", () => skippedFiles(r)] : null,
        ["Branch and comparison…", () => settings(r)]]);
      body.append(el("tr", null,
        el("td", null, el("button", { class: "scope-link", title: r.repo, onclick: () => select(r.repo) }, label),
          el("span", { class: "rmeta" }, ref(r), r.base ? " vs " + r.base : ""),
          el("span", { class: "rmeta when" }, el("span", { class: "st " + badge }, status[r.state] || r.state),
            r.computed_at ? el("span", { title: L.localTime(r.computed_at) }, " " + L.ago(r.computed_at)) : null),
          r.ignored ? el("span", { class: "rmeta" }, r.ignored + (r.ignored === 1 ? " file" : " files") +
            " skipped by .lenscheck/config.json") : null,
          // the reason can list several file paths: keep the row short, open it on demand
          r.error ? el("details", { class: "rmeta err" }, el("summary", null, "Why?"), r.error,
            (r.unread || []).length ? el("div", null, button("Skip these files", () => skipFiles(r), "ghost")) : null) : null),
        count("🔴"), count("🟠"),
        el("td", null,
          r.state === "missing" ? button("Reconnect", () => add(r.repo)) :
            button(r.state === "failed" ? "Retry" : "Scan", () => scan([r]), "", { disabled: busy(r) || unavailable(r) }),
          more)));
    }
    table.append(body);
    return el("section", { class: "card ranking ws-repos" },
      el("div", { class: "ch" }, el("h2", null, "Repositories"),
        button([icon("folder"), "Add repo"], () => add(), "ghost ws-add-narrow")),     // the top bar has it on wider screens
      el("div", { class: "tw" }, table));
  }

  function findings(host, repos, rows, problems, p) {
    const last = p.last && repos.find(r => r.repo === p.last);
    const filters = [["", "Critical & High"], ["new", "New vs base"], ["all", "All severities"],
      ["accepted", "Accepted"], ["unknown", "Unknowns"]];
    const filter = filters.some(([key]) => key === p.filter) ? p.filter : "";
    if (p.severity && ["med","low"].includes(p.severity) && !filter) {
      navigate("audit", { filter: "all", severity: p.severity }); return;
    }
    const initial = last ? last.rows : filter === "all" ? rows.filter(f => !f.accepted) :
      filter === "accepted" ? rows.filter(f => f.accepted) : filter === "unknown" ? rows.filter(f => f.unknowns?.length) :
      filter === "new" ? problems.filter(f => f.new) : problems;
    const same = f => f && f.repo === p.repo && f.sha === p.sha && f.route === p.route;
    const focus = p.finding !== undefined && problems[+p.finding];
    const q = el("input", { class: "inp", type: "search", value: p.search || "", placeholder: "Search findings", "aria-label": "Search findings" });
    const box = el("div", { class: "card" });
    const activeFilter = key => !last && filter === key && !p.severity && p.finding === undefined;
    const sev = el("select", { class: "inp", "aria-label": "Severity", onchange: () => navigate("audit", { filter, severity: sev.value }) },
      el("option", { value: "" }, "Any severity"), Object.keys(L.SEV).map(k =>
        el("option", { value: k, selected: p.severity === k }, L.SEV[k].l)));
    const controls = el("div", { class: "filters" }, el("div", { class: "seg" },
      filters.map(([key, label]) => el("button", { type: "button", "aria-pressed": String(activeFilter(key)),
        onclick: () => navigate("audit", { filter: key }) }, label))), !last && p.finding === undefined ? sev : null, q);
    function draw() {
      const search = q.value.trim().toLowerCase();
      const visible = initial.filter(f => (!p.severity || severities[f.sev] === p.severity) &&
        (p.finding === undefined || (same(focus) && f === focus)) &&
        (!search || [f.route, f.why, f.rule, f.repo, f.loc, f.handler].join(" ").toLowerCase().includes(search)));
      const title = el("div", { class: "ch" }, el("h2", null, visible.length + (visible.length === 1 ? " finding" : " findings")),
        link("Overview", "overview", {}, ""));
      const note = p.finding !== undefined && !same(focus) ? "This report changed. Reopen the finding from Overview." :
        filter === "new" && !repos.some(r => r.base_state === "fresh") ? "Choose a base in the repository menu and scan both branches." :
        "No matches in these results.";
      box.replaceChildren(title, ...(visible.length ? visible.map(f => finding(f, !!last)) : [el("p", { class: "note" }, note)]));
    }
    q.addEventListener("input", () => { params.search = q.value; draw(); });
    const context = last ? "Last known report for " + name(last.repo) + " · " + L.localTime(last.computed_at) + " · " + status[last.state] :
      repos.filter(r => r.state === "fresh").length + " of " + repos.length + " repositories current";
    host.replaceChildren(controls, el("p", { class: "note" }, context, data.policy_note ? " · " + data.policy_note : ""), box);
    draw();
  }

  function finding(f, last) {
    const tracked = data.tracked.find(t => t.repo === f.repo && (t.branch || "") === (f.branch || "") &&
      t.kind === f.kind && t.route === f.route && (t.rule || "") === (f.rule || "") && (t.handler || "") === (f.handler || ""));
    const actions = el("div", { class: "ws-actions" });
    // One way in (the map), the one thing to do here (track), and everything else behind ⋯.
    if (!last) actions.append(L.drillBtns(f, ["map"]),
      tracked ? link("Tracked", "tracked", { status: tracked.status }) : button("Track", async e => {
        const b = e.currentTarget; b.disabled = true;
        try {
          const result = await api("api/tracked", { action: "track", repo: f.repo, branch: f.branch, sha: f.sha, row: f });
          data.tracked = result.items;
          b.replaceWith(link("Tracked", "tracked", {}));
        } catch (err) { b.disabled = false; fail(err); }
      }));
    const { kind, route, rule, handler, loc } = f;
    const go = to => () => { location.hash = to; };
    actions.append(moreMenu("More for " + (f.route || f.handler || f.rule), [
      !last && f.route ? ["Trace this flow", go(L.drill("trace", f))] : null,
      !last && f.rule ? ["Open the rule", go(L.drill("rule", f))] : null,
      !last ? ["Review changes in " + name(f.repo), go(hashOf("impact", { repo: f.repo }))] : null,
      enabled && priority(f) && !last ? ["Ask about this finding", () => window.previewExplanation({ kind: "audit", repo: f.repo,
        branch: f.branch, sha: f.sha, finding: { kind, route, rule, handler, loc } }), { "data-assist": "finding" }] : null,
      ["Add note", () => library.editNote({ kind: "finding", repo: f.repo, branch: f.branch || "",
        sha: f.sha, title: f.route || f.handler || f.rule, route: f.route || "", rule: f.rule || "", handler: f.handler || "", loc: f.loc || "" })]]));
    return el("div", { class: "ws-item" }, L.sevBadge(severities[f.sev]), el("div", { class: "detail" },
      el("strong", null, f.route || f.handler || f.rule), f.new ? el("span", { class: "chip acc" }, "New") : null,
      el("div", { class: "rmeta" }, [name(f.repo), f.branch || "Working tree", L.shortSha(f.sha), L.localTime(data.repos.find(r => r.repo === f.repo)?.computed_at), f.loc, f.rule].filter(Boolean).join(" · ")),
      el("p", null, f.why || f.auth), f.accepted ? el("p", { class: "note" }, "Accepted · " + f.accepted.reason) : null,
      f.known ? el("p", { class: "note" }, "Existing rule exception") : null,
      (f.unknowns || []).map(u => el("div", { class: "note" }, u)), actions));
  }
  return { load, library, repoTabs, name, remember, restored, previous: () => back?.state, collections: () => library.collections(data, group()), assistance: () => enabled, ready: () => !!data, valid, enter, render, selected, add, openRepos, isRemote, inScope };
};
