/* Shared by the dashboard's Findings tab and the map, review and cross-repo pages (hosted dashboard only).

   The server answers at once with the last saved result and starts a background job only when there is nothing
   saved. These helpers show that result, keep polling while a job runs, and let a person press Refresh to
   recompute it against the newest commits.

     LCJobs.show(path, render)      GET `path`; render(view) now and once more when all its jobs finish
     LCJobs.refresh(bodies, path, render)   POST /api/jobs for each body, then show(path, render)
     LCJobs.post(body)              POST one job body; resolves to {jobs: [{job, note}]}
     LCJobs.note(view)              the "as of 14:02 · abc1234 · newer commit available" line
*/
(function () {
  var TOKEN = new URLSearchParams(location.search).get("token") || "";
  var POLL_MS = 2500, MAX_POLL_MS = 10000;

  function withToken(path) {
    if (!TOKEN) return path;
    return path + (path.indexOf("?") < 0 ? "?" : "&") + "token=" + encodeURIComponent(TOKEN);
  }

  function request(path, init) {
    return fetch(withToken(path), init).then(function (r) {
      return r.json().then(function (body) {
        if (!r.ok) {
          var error = new Error(body.error || ("HTTP " + r.status));
          error.status = r.status;
          throw error;
        }
        return body;
      });
    });
  }

  function runningIds(view) {
    var ids = new Set();
    function add(v) {
      if (v && v.state === "running" && v.job) ids.add(v.job.id);
    }
    if (view.targets) {
      view.targets.forEach(function (t) { add(t); add(t.base); });
      add(view.cross);
    } else add(view);
    return Array.from(ids);
  }

  function status(id) {
    return request("api/jobs/" + encodeURIComponent(id)).catch(function (e) {
      if (e.status === 404) return null;  // finished jobs can age out of the job table
      throw e;
    });
  }

  /* Keep the saved result visible until all the jobs on it settle. Returns stop(). */
  function show(path, render, onError) {
    var stopped = false, timer = null;
    function fail(e) {
      if (!stopped && onError) onError(e);
    }
    function poll(ids, delay) {
      timer = setTimeout(function () {
        Promise.all(ids.map(status)).then(function (jobs) {
          if (stopped) return;
          var pending = ids.filter(function (id, i) {
            return jobs[i] && (jobs[i].state === "queued" || jobs[i].state === "running");
          });
          if (pending.length) poll(pending, Math.min(delay * 2, MAX_POLL_MS));
          else load();
        }).catch(fail);
      }, delay);
    }
    function load() {
      request(path).then(function (view) {
        if (stopped) return;
        render(view);
        var ids = runningIds(view);
        if (!stopped && ids.length) poll(ids, POLL_MS);
      }).catch(fail);
    }
    load();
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
    if (view.state === "stale") parts.push(/(^|\.\.)wt-/.test(view.sha || "") ? "the files changed since this report, press Refresh" : "a newer commit exists, press Refresh");
    if (view.error) parts.push("last refresh failed: " + view.error);
    if (view.throttled) parts.push("refreshed a moment ago: press Refresh again in a minute");
    return parts.filter(Boolean).join(" · ");
  }

  window.LCJobs = { show: show, refresh: refresh, post: post, request: request, note: note, when: when,
                    token: TOKEN, withToken: withToken };
})();
