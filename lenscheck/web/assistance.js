/* Local sessions only. A preview is single-use and bound to the selected agent and model. */
(() => {
  "use strict";
  const post = body => LCJobs.request("api/assist", { method: "POST", body: JSON.stringify(body),
    headers: { "Content-Type": "application/json", "X-Lenscheck": "1" } });
  const choices = new Map();
  function saved(key, fallback = "") {
    if (choices.has(key)) return choices.get(key);
    try { return localStorage.getItem("lenscheck.ai." + key) ?? fallback; } catch (_) { return fallback; }
  }
  function save(key, value) {
    choices.set(key, value);
    try { localStorage.setItem("lenscheck.ai." + key, value); } catch (_) {}
  }

  // Only Preferences writes defaults. Overrides live for one panel.
  async function picker(root, onChange) {
    const { el } = window.LC, prefs = !onChange;
    root.textContent = "Checking installed agents…";
    const { agents } = await post({ action: "agents" });
    if (!root.isConnected) return;
    const select = el("select", { class: "inp", "aria-label": prefs ? "Default agent" : "Agent" },
      agents.map(a => el("option", { value: a.id }, a.name + (a.path ? "" : " · Set up"))));
    select.value = saved("agent", "claude");
    if (!select.value) throw new Error("Select a new default agent in Preferences.");
    const model = el("input", { class: "inp", "aria-label": "Model", placeholder: "Agent default",
      maxlength: 120, autocomplete: "off", spellcheck: "false" });
    const models = el("datalist", { id: prefs ? "defaultModels" : "requestModels" });
    const info = el("div", { class: "ai-detail" }), status = el("div", { class: "note", role: "status" });
    const test = el("button", { class: "btn", type: "button", onclick: check }, "Test connection");
    let active, version = 0;
    function changed() {
      if (prefs) save("model." + active.id, model.value.trim());
      else onChange(active, model.value.trim());
    }
    async function check() {
      const mine = ++version;
      test.disabled = true;
      status.textContent = "Checking locally…";
      try {
        const res = await post({ action: "test", agent: active.id });
        if (mine !== version) return;
        status.textContent = res.message;
        if (res.models) {
          models.replaceChildren(...res.models.map(value => el("option", { value })));
          if (!res.models.length) status.textContent = "No local models found. Download a model in Ollama.";
        }
      } catch (err) {
        if (mine === version) status.textContent = err.message;
      } finally { if (mine === version) test.disabled = false; }
    }
    function update() {
      version++;
      active = agents.find(a => a.id === select.value);
      test.disabled = !active.path;
      status.textContent = "";
      model.value = saved("model." + active.id);
      model.placeholder = active.id === "ollama" ? "Choose a local model" : "Agent default";
      models.replaceChildren();
      model.removeAttribute("list");
      info.replaceChildren();
      if (prefs || !active.path) {
        if (active.path) info.append(el("code", null, active.path));
        if (active.setting) info.append(el("div", null, "Set ", el("code", null, active.setting),
          " to an absolute path in ", el("code", null, "~/.config/lenscheck/app.env"), " and restart to ",
          active.path ? "change the executable." : "connect this agent."));
      }
      if (active.id === "custom") info.append(el("strong", null,
        "Only use a trusted wrapper. It runs with your account permissions and must support read-only JSON output."));
      if (active.id === "ollama") {
        model.setAttribute("list", models.id);
        check();
      }
      if (!prefs) changed();
    }
    select.onchange = () => {
      if (prefs) save("agent", select.value);
      update();
    };
    model.oninput = changed;
    root.replaceChildren(el("div", { class: "ai-fields" },
      el("label", null, prefs ? "Default agent" : "Agent", select), el("label", null, "Model", model, models)),
      info, el("div", { class: "ai-check" }, prefs ? test : null, status));
    if (prefs) root.append(el("p", { class: "note" },
      "Every request needs a preview and your approval. Source snippets are off by default. Your provider may charge for usage."));
    update();
  }

  window.agentPreferences = root => picker(root).catch(err => { root.textContent = err.message; });

  window.previewExplanation = function (selection) {
    const { el, desktop } = window.LC;
    const panel = el("dialog", { id: "assistPanel", class: "lc", "aria-label": "Ask AI" });
    const task = el("select", { class: "inp", "aria-label": "Task", onchange: preview },
      el("option", { value: "explain" }, "Explain this " + (selection.kind === "comparison" ? "change" : selection.kind === "audit" ? "finding" : "flow")),
      el("option", { value: "verify" }, "What should I verify?"), el("option", { value: "tests" }, "Suggest tests"));
    const snippets = el("input", { type: "checkbox", onchange: preview });
    const settings = el("div"), heading = el("h2", null, "Ask AI");
    let previous = "", choices = [];
    const evidence = el("details", { hidden: true });
    function initChoices(ids) {
      if (!desktop || choices.length || ids.length < 2) return;
      choices = ids.map(id => el("input", { type: "checkbox", value: id, checked: true, onchange: preview }));
      evidence.append(el("summary", null, "Select evidence"), el("div", { class: "lib-fields ai-evidence" },
        choices.map(box => el("label", null, box, box.value))));
      evidence.hidden = false;
      fields.append(evidence);
    }
    const question = el("textarea", { class: "inp", rows: 2, maxlength: 600, oninput: preview,
      placeholder: "Optional question about this evidence", "aria-label": "Question" });
    const include = el("input", { type: "checkbox", onchange: preview });
    const context = el("label", { class: "ai-enable" }, include, "Include previous answer (up to 4,000 characters)");
    const fields = el("fieldset", { class: "ai-controls" }, settings, el("label", null, "Task", task),
      question, selection.kind === "comparison" ? null : el("label", { class: "ai-enable" }, snippets, "Include source snippets"));
    const payload = el("pre", { tabindex: 0 }), response = el("div", { role: "status" });
    const close = el("button", { class: "btn", onclick: () => panel.close() }, "Cancel");
    const send = el("button", { class: "btn pri", disabled: true, onclick: submit }, "Send");
    const manage = desktop && el("button", { class: "btn", onclick: () => {
      panel.close(); document.getElementById("preferences").click();
    } }, "Manage agents");
    const notice = el("p", { class: "note" });
    panel.append(el("div", { class: "dlg" }, el("div", { class: "ai-title" }, heading, manage || null),
      el("p", { class: "note" }, selection.repo.split("/").pop() + " · " +
        (selection.branch || "Working tree") + " · " + selection.sha.slice(0, 10)),
      fields, el("strong", null, "Prompt preview"), notice, payload,
      el("div", { class: "acts" }, close, send), response));
    document.body.append(panel);
    let current, agent, model, version = 0, timer;
    function cancel() {
      version++;
      clearTimeout(timer);
      if (current) post({ action: "cancel", ticket: current.ticket }).catch(() => {});
      current = null;
    }
    panel.addEventListener("close", () => { cancel(); panel.remove(); }, { once: true });
    panel.showModal();
    function preview() {
      cancel();
      const mine = version;
      send.disabled = true;
      response.textContent = "";
      if (!agent) return;
      send.textContent = "Send to " + agent.name;
      notice.textContent = (selection.kind === "comparison" ? "Includes change labels and identifiers. " : "") +
        (snippets.checked ? "Check snippets for secrets. " : "Source snippets excluded. ") +
        (agent.id === "ollama" ? "Sent to local Ollama." : "Your agent processes this prompt. Usage charges may apply.");
      payload.textContent = "Preparing the preview…";
      timer = setTimeout(async () => {
        try {
          const result = await post({ ...selection, action: "preview", task: task.value,
            agent: agent.id, model, snippets: snippets.checked, question: question.value,
            evidence: choices.length ? choices.filter(box => box.checked).map(box => box.value) : undefined,
            previous: include.checked ? previous : "" });
          if (mine !== version || !panel.open) {
            post({ action: "cancel", ticket: result.ticket }).catch(() => {});
            return;
          }
          initChoices(result.ids);
          current = result;
          payload.textContent = result.prompt;
          send.disabled = !result.available;
          if (!result.available) response.textContent = "Set up this agent or choose another one.";
        } catch (e) { if (mine === version) payload.textContent = e.message; }
      }, 150);
    }
    async function submit() {
      if (send.disabled) return;
      if (!current) return preview();
      const mine = version;
      send.disabled = fields.disabled = true;
      if (manage) manage.disabled = true;
      response.textContent = "Waiting for " + agent.name + "…";
      try {
        const result = await post({ action: "send", ticket: current.ticket });
        if (!panel.open || mine !== version) return;
        response.replaceChildren(el("h3", null, agent.name + " suggestions"), el("p", { class: "note" },
          "Check these suggestions against the original report. They cannot change the verdict."));
        for (const note of result.notes) {
          response.append(el("p", null, note.text), el("div", { class: "drill" }, note.refs.map(id =>
            el("button", { class: "btn", onclick: () => {
              const text = payload.firstChild, pos = text.data.indexOf('"id": "' + id + '"');
              if (pos < 0) return;
              const range = document.createRange();
              range.setStart(text, pos); range.setEnd(text, text.data.indexOf("}", pos));
              payload.focus();
              const selected = window.getSelection();
              selected.removeAllRanges(); selected.addRange(range);
              payload.scrollTop += range.getBoundingClientRect().top - payload.getBoundingClientRect().top - 12;
            } }, "Evidence " + id))));
        }
        previous = [question.value.trim(), ...result.notes.map(n => n.text + " [" + n.refs.join(", ") + "]")]
          .filter(Boolean).join("\n").slice(0, 4000);
        response.append(el("button", { class: "btn", onclick: () => {
          fields.disabled = fields.hidden = send.hidden = false;
          if (manage) manage.hidden = manage.disabled = false;
          heading.textContent = "Ask a follow-up";
          question.value = "";
          snippets.checked = include.checked = false;
          fields.append(context);
          close.textContent = "Cancel";
          preview();
          question.focus();
        } }, "Ask a follow-up"));
        heading.textContent = agent.name + " review";
        close.textContent = "Close";
        send.hidden = fields.hidden = true;
        if (manage) manage.hidden = true;
      } catch (e) {
        response.textContent = e.message;
        fields.disabled = false;
        if (manage) manage.disabled = false;
        send.textContent = "Preview again";
        send.disabled = false;
      } finally {
        current = null;
        if (panel.open) response.scrollIntoView({ block: "nearest" });
      }
    }
    picker(settings, (choice, value) => {
      if (agent && choice.id !== agent.id) include.checked = false;
      agent = choice; model = value; preview();
    }).catch(e => { response.textContent = e.message; });
  };
})();
