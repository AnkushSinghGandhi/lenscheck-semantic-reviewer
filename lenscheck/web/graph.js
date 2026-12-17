/* The endpoint flow graph: route → handler → tables, outside calls, tasks and cache keys, as one SVG string.
   Shared by map.html and the dashboard's Repo map view. Every label goes through esc().

     LCGraph.draw(graph)     the SVG markup for {nodes, edges} (the map's per-endpoint `graph`)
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

  function draw(g) {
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
      return '<g' + click + ' data-g="' + gk + '" data-gx="' + esc(tip) + '"><rect x="' + x + '" y="' + (y - boxH / 2) +
        '" width="' + ww + '" height="' + boxH + '" rx="6" fill="var(--panel)" stroke="' + stroke + '" stroke-width="1.8"/>' +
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
      return '<path d="M' + x1 + "," + y1 + " C" + mx + "," + y1 + " " + mx + "," + y2 + " " + x2 + "," + y2 +
        '" fill="none" stroke="' + col + '" stroke-width="1.4" opacity=".55"/>' +
        '<text class="elabel" x="' + lx + '" y="' + ly + '" text-anchor="' + anchor + '" opacity=".85" data-g="edge-label" data-gx="' +
        esc(k) + '">' + esc(k) + '</text>';
    }

    var width = (dbt.length ? colT + maxW(dbt) : colL + maxW(leaves)) + 24;
    return '<svg class="lc-graph" width="100%" viewBox="0 0 ' + width + " " + H + '" style="max-width:' + width + 'px">' +
      g.edges.map(edgeSvg).join("") + g.nodes.map(nodeSvg).join("") + "</svg>";
  }

  window.LCGraph = { draw: draw, onNode: null };
})();
