/* Shared by the dashboard's Audit tab and the map, review and cross-repo pages (hosted dashboard only).

   The server answers at once with the last saved result and starts a background job only when there is nothing
   saved. These helpers show that result, keep polling while a job runs, and let a person press Refresh to
   recompute it against the newest commits.

     LCJobs.show(path, render)      GET `path`; render(view) now, and again whenever a running job finishes
     LCJobs.refresh(bodies, path, render)   POST /api/jobs for each body, then show(path, render)
     LCJobs.post(body)              POST one job body; resolves to {jobs: [{job, note}]}
     LCJobs.note(view)              the "as of 14:02 · abc1234 · newer commit available" line
*/
(function () {
  var TOKEN = new URLSearchParams(location.search).get("token") || "";
  var POLL_MS = 2500;

  function withToken(path) {
    if (!TOKEN) return path;
    return path + (path.indexOf("?") < 0 ? "?" : "&") + "token=" + encodeURIComponent(TOKEN);
  }

  function request(path, init) {
    // the job API: a local server still answers its old pages' direct calls on the same paths without this
    init = Object.assign({}, init || {});
    init.headers = Object.assign({ "X-Lenscheck-View": "job" }, init.headers || {});
    return fetch(withToken(path), init).then(function (r) {
      return r.json().then(function (body) {
        if (!r.ok) throw new Error(body.error || ("HTTP " + r.status));
        return body;
      });
    });
  }

  function running(view) {
    var views = view && view.targets ? view.targets : [view];
    return views.some(function (v) { return v && v.state === "running"; });
  }

  /* Render the saved result, then keep asking while any job on it runs. Returns stop(). */
  function show(path, render, onError) {
    var stopped = false, timer = null;
    function tick() {
      request(path).then(function (view) {
        if (stopped) return;
        render(view);
        if (running(view)) timer = setTimeout(tick, POLL_MS);
      }).catch(function (e) {
        if (!stopped && onError) onError(e);
      });
    }
    tick();
    return function () { stopped = true; clearTimeout(timer); };
  }

  function post(body) {
    return request("api/jobs", {
      method: "POST", headers: { "Content-Type": "application/json", "X-Lenscheck": "1" },
      body: JSON.stringify(body)
    });
  }

  function refresh(bodies, path, render, onError) {
    return Promise.all([].concat(bodies).map(post)).then(function (res) {
      // pressed again within the throttle: say so on the first render instead of silently doing nothing
      var first = res.some(function (d) { return (d.jobs || []).some(function (j) { return j.note === "throttled"; }); });
      return show(path, function (view) {
        if (first) { first = false; view = Object.assign({}, view, { throttled: true }); }
        render(view);
      }, onError);
    }).catch(function (e) {
      if (onError) onError(e);
    });
  }

  function when(iso) {
    if (!iso) return "";
    var d = new Date(iso);
    return isNaN(d) ? iso : d.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  }

  function note(view) {
    if (!view) return "";
    if (view.state === "running") return view.data ? "refreshing… showing the saved result below" : "analysing… first run can take a minute";
    if (view.state === "missing") return "nothing saved yet";
    if (view.state === "failed" && !view.data) return "failed: " + (view.error || "unknown error");
    var short = (view.sha || "").replace(/[0-9a-f]{8,}/g, function (h) { return h.slice(0, 7); });   // a review has base..head
    var parts = ["as of " + when(view.computed_at), short];
    if (view.state === "stale") parts.push("a newer commit exists, press Refresh");
    if (view.error) parts.push("last refresh failed: " + view.error);
    if (view.throttled) parts.push("refreshed a moment ago: press Refresh again in a minute");
    return parts.filter(Boolean).join(" · ");
  }

  window.LCJobs = { show: show, refresh: refresh, post: post, request: request, note: note, when: when,
                    token: TOKEN, withToken: withToken };
})();
