/* The endpoint flow graph: route → handler → tables, outside calls, tasks and cache keys, as one SVG string.
   Shared by map.html and the dashboard's Repo map view. Every label goes through esc().

     LCGraph.draw(graph)     the SVG markup for {nodes, edges}: the map's per-endpoint graph, or a review's before → after
                             graph, whose nodes and edges carry a `state` (added, removed, same: dimmed)
     LCGraph.blast(graph)    a review's blast radius as a ranked list (HTML): each table, service or job two or more
                             changed endpoints touch; an endpoint chip carries data-route for the page to jump to
     LCGraph.onNode          set by the page: called as onNode(loc, element) when a node with a source line is clicked
*/
(function () {
  var esc = function (s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  };
  var clip = function (s, n) { s = s || ""; return s.length > n ? s.slice(0, n - 1) + "…" : s; };
  // glossary keys (web/glossary.js) for the node types
  var G_NODE = { route: "node-route", handler: "node-handler", table: "node-table", table_write: "node-table-write",
                 dbtable: "node-dbtable", external: "node-external", async: "node-async", cache: "node-cache" };

  var SEVKEY = { "🔴": "crit", "🟠": "high", "🟡": "med", "🟢": "low" };

  function draw(g) {
    var diff = g.nodes.some(function (n) { return n.state; }) || g.edges.some(function (e) { return e.state; });
    var byType = function (t) { return g.nodes.filter(function (n) { return n.type === t; }); };
    var route = byType("route"), handler = byType("handler");
    var leaves = g.nodes.filter(function (n) { return ["route", "handler", "dbtable"].indexOf(n.type) < 0; });
    var dbt = byType("dbtable");
    var rowH = 44, top = 24, colR = 16, boxH = 26, LABELGAP = 130;
    var w = function (lbl) { return Math.min(260, Math.max(90, clip(lbl, 34).length * 7.2 + 22)); };
    var maxW = function (list) { return list.reduce(function (m, n) { return Math.max(m, w(n.label)); }, 90); };
    var colH = colR + maxW(route) + LABELGAP, colL = colH + maxW(handler) + 90;
    var rows = Math.max(route.length, handler.length, leaves.length, 1), H = rows * rowH + top * 2, yMid = H / 2, pos = {};
    var place = function (list, x) {
      var s = yMid - (list.length - 1) * rowH / 2;
      list.forEach(function (n, i) { pos[n.id] = [x, s + i * rowH]; });
    };
    place(route, colR); place(handler, colH); place(leaves, colL);
    var colT = colL + maxW(leaves) + 90;
    dbt.forEach(function (n) {
      var pe = g.edges.find(function (e) { return e.to === n.id; });
      pos[n.id] = [colT, (pe && pos[pe.from]) ? pos[pe.from][1] : yMid];
    });

    function nodeSvg(n) {
      var x = pos[n.id][0], y = pos[n.id][1], ww = w(n.label), stroke = "#6e7681", kind = n.kind || "";
      if (n.type === "handler") stroke = "var(--link)";
      else if (n.type === "external") stroke = "var(--crit)";
      else if (n.type === "async") stroke = "var(--purple)";
      else if (n.type === "cache") stroke = "#39c5cf";
      else if (n.type === "dbtable") stroke = n.explicit === false ? "#8b6f3f" : "#57ab5a";
      else if (n.type === "table") stroke = kind.indexOf("write") >= 0 ? "var(--high)" : "#6e7681";
      else if (n.type === "route") stroke = "#8b949e";
      var pii = n.pii ? '<circle cx="' + (x + ww - 8) + '" cy="' + (y - boxH / 2 + 2) + '" r="5" fill="var(--crit)" data-g="pii-dot"></circle>' : "";
      var tip = [n.label, n.type === "handler" && n.auth ? n.auth : "", n.loc || "", n.loc ? "(click for source)" : ""]
        .filter(Boolean).join("  ·  ");
      var click = n.loc ? ' data-loc="' + esc(n.loc) + '" onclick="LCGraph.onNode&&LCGraph.onNode(this.dataset.loc,this)" style="cursor:pointer"' : "";
      var gk = G_NODE[n.type === "table" && kind.indexOf("write") >= 0 ? "table_write" : n.type] || "graph";
      // before → after: what is new stands out, what went is dashed, the rest is dimmed but legible
      var st = diff ? (n.state || "same") : "", op = st === "same" ? 0.45 : st === "removed" ? 0.62 : 1;
      // inline style: a page's `svg text {fill}` rule would beat a fill attribute
      var mark = st === "added" ? '<text x="' + (x - 11) + '" y="' + (y + 4) + '" style="fill:var(--low)" font-weight="700">+</text>'
        : st === "removed" ? '<text x="' + (x - 11) + '" y="' + (y + 4) + '" style="fill:var(--crit)" font-weight="700">−</text>' : "";
      return '<g' + click + ' opacity="' + op + '" data-g="' + gk + '" data-gx="' + esc(tip) + '">' + mark + '<rect x="' + x +
        '" y="' + (y - boxH / 2) + '" width="' + ww + '" height="' + boxH + '" rx="6" fill="var(--panel)" stroke="' + stroke +
        '" stroke-width="' + (st === "added" ? 2.4 : 1.8) + '"' + (st === "removed" ? ' stroke-dasharray="4 3"' : "") + '/>' +
        '<text x="' + (x + 9) + '" y="' + (y + 4) + '">' + esc(clip(n.label, 34)) + '</text>' + pii + '</g>';
    }

    function edgeSvg(e) {
      var s = pos[e.from], t = pos[e.to];
      if (!s || !t) return "";
      var from = g.nodes.find(function (n) { return n.id === e.from; });
      var x1 = s[0] + w(from.label), y1 = s[1], x2 = t[0], y2 = t[1], mx = (x1 + x2) / 2, k = e.kind || "";
      var col = k.indexOf("write") >= 0 ? "var(--high)" : k === "calls" ? "var(--crit)" :
        k === "dispatches" ? "var(--purple)" : k.indexOf("table") === 0 ? "#57ab5a" : "#6e7681";
      var horiz = Math.abs(y1 - y2) < 8, lx = horiz ? (x1 + x2) / 2 : x2 - 8, ly = horiz ? y1 - 9 : y2 - 6, anchor = horiz ? "middle" : "end";
      var st = diff ? (e.state || "same") : "";
      var lineOp = !st ? 0.55 : st === "same" ? 0.3 : st === "removed" ? 0.55 : 0.95;
      var labelOp = !st ? 0.85 : st === "same" ? 0.7 : st === "removed" ? 0.75 : 1;
      return '<path d="M' + x1 + "," + y1 + " C" + mx + "," + y1 + " " + mx + "," + y2 + " " + x2 + "," + y2 +
        '" fill="none" stroke="' + col + '" stroke-width="' + (st === "added" ? 1.9 : st ? 1.3 : 1.4) + '" opacity="' + lineOp + '"' +
        (st === "removed" ? ' stroke-dasharray="5 4"' : "") + '/>' +
        '<text class="elabel" x="' + lx + '" y="' + ly + '" text-anchor="' + anchor + '" opacity="' + labelOp + '" data-g="edge-label" data-gx="' +
        esc(k) + '">' + esc(k) + '</text>';
    }

    var width = (dbt.length ? colT + maxW(dbt) : colL + maxW(leaves)) + 24;
    return '<svg class="lc-graph" width="100%" viewBox="0 0 ' + width + " " + H + '" style="max-width:' + width + 'px">' +
      g.edges.map(edgeSvg).join("") + g.nodes.map(nodeSvg).join("") + "</svg>";
  }

  // a review's blast radius, ranked: what many changed endpoints share is where one bug ripples furthest
  function blast(g) {
    var eps = {}, byRes = {};
    g.nodes.forEach(function (n) { if (n.type === "endpoint") eps[n.id] = { route: n.label, sev: n.sev }; });
    g.edges.forEach(function (e) { (byRes[e.to] = byRes[e.to] || {})[e.from] = 1; });
    var res = g.nodes.filter(function (n) { return n.type !== "endpoint" && (n.shared || 0) >= 2; })
      .map(function (n) { return { label: n.label, type: n.type, shared: n.shared, users: Object.keys(byRes[n.id] || {}) }; })
      .sort(function (a, b) { return b.shared - a.shared; });
    if (!res.length) return "";
    var WORD = { table: "table", external: "external", async: "async job" }, max = res[0].shared;
    var rank = function (s) { return ["🔴", "🟠", "🟡", "🟢"].indexOf(s); };
    return '<div class="blast-list">' + res.map(function (r) {
      var chips = r.users.map(function (id) { return eps[id]; }).filter(Boolean)
        .sort(function (a, b) { return rank(a.sev) - rank(b.sev); })
        .map(function (e) {
          return '<button type="button" class="blast-ep" data-route="' + esc(e.route) + '"><i class="dot ' + (SEVKEY[e.sev] || "") +
            '"></i>' + esc(e.route) + '</button>';
        }).join("");
      return '<details class="blast-row"><summary><span class="chip">' + (WORD[r.type] || esc(r.type)) + '</span>' +
        '<span class="blast-name mono" title="' + esc(r.label) + '">' + esc(r.label) + '</span>' +
        '<span class="blast-track"><span class="blast-fill ' + esc(r.type) + '" style="width:' + Math.max(6, Math.round(r.shared / max * 100)) +
        '%"></span></span><span class="blast-count" data-g="blast-count">' + r.shared + ' endpoints</span></summary>' +
        '<div class="blast-eps">' + chips + '</div></details>';
    }).join("") + "</div>";
  }

  window.LCGraph = { draw: draw, blast: blast, onNode: null };
})();
