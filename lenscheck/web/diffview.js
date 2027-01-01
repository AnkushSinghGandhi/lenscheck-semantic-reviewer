/* A unified diff, made readable: files and hunks with line numbers, a change's lines marked, and a badge on each
   file for every finding that touches it. Used by the dashboard's Review changes.

     LCDiff.parse(raw)                 [{path, adds, dels, hunks: [{header, lines: [{t: add|del|ctx, o, n, x}]}]}]
     LCDiff.filesOf(change)            the files a change's facts sit in (its `investigate` locations)
     LCDiff.linesOf(change, path)      the head-side lines of `path` those facts point at
     LCDiff.html(files, opts)          HTML. opts.only: a Set of paths to show; opts.highlight: {path: Set of lines};
                                       opts.findings: {path: [{sev, route}]}, each a badge with data-route
*/
(function () {
  var KEY = { "🔴": "crit", "🟠": "high", "🟡": "med", "🟢": "low" };
  var esc = function (s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  };

  function parse(raw) {
    var files = [], f = null, oldNo = 0, newNo = 0;
    (raw || "").split("\n").forEach(function (l) {
      if (l.indexOf("diff --git") === 0) { f = { path: "", adds: 0, dels: 0, hunks: [] }; files.push(f); return; }
      if (!f) return;
      if (l.indexOf("+++ ") === 0) { var p = l.slice(4).replace(/^b\//, "").trim(); if (p !== "/dev/null") f.path = p; return; }
      if (l.indexOf("--- ") === 0) { var q = l.slice(4).replace(/^a\//, "").trim(); if (!f.path && q !== "/dev/null") f.path = q; return; }
      if (l.indexOf("@@") === 0) {
        var m = /@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(l);
        if (m) { oldNo = +m[1]; newNo = +m[2]; }
        f.hunks.push({ header: l, lines: [] });
        return;
      }
      if (!f.hunks.length) return;                    // index / mode lines before the first hunk
      var h = f.hunks[f.hunks.length - 1];
      if (l[0] === "+") { h.lines.push({ t: "add", o: "", n: newNo++, x: l.slice(1) }); f.adds++; }
      else if (l[0] === "-") { h.lines.push({ t: "del", o: oldNo++, n: "", x: l.slice(1) }); f.dels++; }
      else if (l[0] !== "\\") h.lines.push({ t: "ctx", o: oldNo++, n: newNo++, x: l.slice(1) });   // "\ No newline…"
    });
    return files.filter(function (f) { return f.path; });
  }

  function filesOf(c) {
    var s = new Set();
    (c.investigate || []).forEach(function (i) {
      var p = (i.where || "").split(":")[0];
      if (p && (p.indexOf("/") >= 0 || /\.py$/.test(p))) s.add(p);
    });
    return s;
  }

  function linesOf(c, path) {
    var s = new Set();
    (c.investigate || []).forEach(function (i) {
      var parts = (i.where || "").split(":");
      if (parts[0] === path && parts[1]) s.add(+parts[1]);
    });
    return s;
  }

  function html(files, opts) {
    opts = opts || {};
    var only = opts.only, ff = opts.findings || {}, hl = opts.highlight || {};
    var list = files.filter(function (f) { return !only || only.has(f.path); });
    if (!list.length) return '<p class="note">No diff for these files.</p>';
    var open = list.length <= 8;                      // a big change starts folded
    return list.map(function (f) {
      var badges = (ff[f.path] || []).map(function (x) {
        return '<button type="button" class="fbadge" data-route="' + esc(x.route) + '" data-g="diff-mapped"><i class="dot ' +
          (KEY[x.sev] || "") + '"></i>' + esc(x.route) + '</button>';
      }).join("");
      var H = hl[f.path];
      var body = f.hunks.map(function (h) {
        return '<div class="dhunk">' + esc(h.header) + '</div>' + h.lines.map(function (ln) {
          return '<div class="dline ' + ln.t + (H && ln.n && H.has(ln.n) ? " hl" : "") + '"><span class="dno">' + ln.o +
            '</span><span class="dno">' + ln.n + '</span><span class="dtx">' + esc(ln.x) + '</span></div>';
        }).join("");
      }).join("");
      return '<details class="difffile"' + (open ? " open" : "") + '><summary class="dfhead" data-g="diff-file"><span class="dfpath mono">' +
        esc(f.path) + '</span><span class="dfstat"><span class="pls">+' + f.adds + '</span> <span class="mns">−' + f.dels +
        '</span></span>' + badges + '</summary><div class="dfbody">' + body + '</div></details>';
    }).join("");
  }

  window.LCDiff = { parse: parse, filesOf: filesOf, linesOf: linesOf, html: html };
})();
