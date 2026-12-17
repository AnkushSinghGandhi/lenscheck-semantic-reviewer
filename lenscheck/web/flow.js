/* The flow page: the overview infographic, story lanes, table timeline and every step with its source.
   Shared by flow.template.html (`flow --html` exports, local `lenscheck serve`) and the dashboard's Flow view,
   so both draw the same thing from the same code (like graph.js for the endpoint graph).

     LCFlow.render(root, data)   draw flow.page_data `data` into `root`
*/
(function () {
var CSS = ".lcflow h1{font-size:20px;margin:4px 0 2px}\n.lcflow .meta{color:var(--mut);font-size:12.5px;margin-bottom:6px}\n.lcflow .badge{display:inline-block;padding:1px 8px;border-radius:5px;font-size:11px;font-weight:700;\n  background:rgba(124,116,240,.14);color:var(--acc)}\n.lcflow .badge.red{background:rgba(248,81,73,.14);color:var(--crit)}\n.lcflow .badge.amber{background:rgba(219,143,43,.14);color:var(--high)}\n.lcflow .badge.green{background:rgba(63,185,80,.14);color:var(--low)}\n.lcflow .badge.alt{background:rgba(188,140,255,.14);color:var(--purple)}\n.lcflow .stats{color:var(--mut);font-size:12.5px;display:flex;gap:14px;flex-wrap:wrap;margin:6px 0 2px}\n.lcflow .stats b{color:var(--fg)}\n.lcflow h2{font-size:15px;margin:26px 0 8px;border-bottom:1px solid var(--line);padding-bottom:6px}\n.lcflow .toolbar{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-bottom:10px}\n.lcflow input,.lcflow button{background:var(--panel);border:1px solid var(--line);color:var(--fg);border-radius:8px;\n  padding:7px 10px;font-size:13px;font-family:inherit}\n.lcflow button{cursor:pointer}button:hover{border-color:var(--acc)}\n.lcflow label.chk{display:inline-flex;gap:6px;align-items:center;color:var(--mut);font-size:12.5px;cursor:pointer}\n.lcflow [data-f=q]{min-width:260px;flex:1;max-width:420px}\n.lcflow .none{color:var(--faint);font-size:12.5px;padding:6px 0}\n.lcflow .lanes{overflow-x:auto;padding-bottom:4px}\n.lcflow .lanes-grid{display:grid;gap:10px;min-width:max-content}\n.lcflow .lane-head{font-weight:800;font-size:12.5px;color:var(--acc);text-transform:uppercase;letter-spacing:.05em;\n  padding:4px 2px;border-bottom:1px solid var(--line)}\n.lcflow .arrow{color:var(--mut);font-size:12px;padding:2px 4px}\n.lcflow .arrow.alt{color:var(--purple);font-weight:700}\n.lcflow .pcard{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--acc);border-radius:10px;\n  padding:10px 12px;cursor:pointer;max-width:520px}\n.lcflow .pcard:hover{border-color:var(--acc)}\n.lcflow .pcard .phead{font-weight:700;font-size:13px;margin-bottom:2px}\n.lcflow .pcard .when{color:var(--mut);font-size:11.5px;margin-bottom:4px}\n.lcflow .chips{display:flex;gap:5px;flex-wrap:wrap;margin:4px 0}\n.lcflow .tchip{display:inline-block;border:1px solid var(--line);border-radius:2em;padding:1px 8px;font-size:11.5px;\n  color:var(--mut);white-space:nowrap}\n.lcflow .tchip.w{color:var(--crit);border-color:rgba(248,81,73,.45)}\n.lcflow .tchip.r{color:var(--link);border-color:rgba(122,162,255,.45)}\n.lcflow .tchip.rw{color:var(--purple);border-color:rgba(188,140,255,.45)}\n.lcflow .tchip.ext{color:var(--high);border-color:rgba(219,143,43,.45)}\n.lcflow .cut{color:var(--high);font-size:11.5px}\n.lcflow .cands{color:var(--mut);font-size:11.5px;margin-top:4px}\n.lcflow .shot{height:58px;max-width:110px;object-fit:cover;border:1px solid var(--line);border-radius:6px;\n  margin:6px 6px 0 0;cursor:zoom-in}\n.lcflow .trow{display:flex;gap:6px;align-items:center;flex-wrap:wrap;padding:5px 0;border-bottom:1px solid var(--line)}\n.lcflow .tname{font-weight:700;font-size:12.5px;min-width:180px;font-family:ui-monospace,Menlo,monospace}\n.lcflow .ev{font-size:11.5px;padding:2px 8px;border-radius:2em;color:var(--mut)}\n.lcflow .ev.maybe{border-style:dashed}\n.lcflow .ev .op{font-weight:800}\n.lcflow details.phase{background:var(--card);border:1px solid var(--line);border-radius:9px;margin-bottom:8px;overflow:hidden}\n.lcflow details.phase>summary{cursor:pointer;padding:8px 12px;font-size:13px;font-weight:700;list-style:none}\n.lcflow details.phase>summary::-webkit-details-marker{display:none}\n.lcflow details.phase>summary:hover{background:rgba(255,255,255,.03)}\n.lcflow ul.tree{list-style:none;margin:0;padding:4px 12px 12px 22px}\n.lcflow ul.tree ul{list-style:none;padding-left:18px;border-left:1px solid var(--line)}\n.lcflow li.step{padding:3px 4px;border-radius:6px;font-size:12.5px;cursor:pointer;position:relative}\n.lcflow li.step:hover{background:rgba(124,116,240,.10)}\n.lcflow li.step .mk{color:var(--acc);font-weight:800;font-size:11px;display:inline-block;min-width:24px}\n.lcflow li.step .loc{color:var(--faint);font-size:11px}\n.lcflow li.step .kv{color:var(--mut);font-family:ui-monospace,Menlo,monospace;font-size:11.5px}\n.lcflow li.guard{color:var(--high);font-size:11.5px;font-family:ui-monospace,Menlo,monospace}\n.lcflow li.step.hit{background:rgba(219,143,43,.18)}\n.lcflow li.step.flash{background:rgba(124,116,240,.30)}\n.lcflow [data-f=code]{position:fixed;top:54px;right:0;width:min(560px,48vw);height:calc(100vh - 54px);display:none;\n  background:var(--panel);border-left:1px solid var(--line);z-index:30;overflow:auto;\n  box-shadow:-12px 0 34px rgba(0,0,0,.35)}\n.lcflow .codetop{display:flex;gap:8px;align-items:center;padding:10px 12px;border-bottom:1px solid var(--line);\n  position:sticky;top:0;background:var(--panel)}\n.lcflow .codetop .mono{flex:1;font-size:12px;overflow-wrap:anywhere}\n.lcflow .codetop button{padding:2px 7px}\n.lcflow .codebox{padding:8px 0;overflow-x:auto}\n.lcflow .cline{display:flex;font-size:12px;line-height:1.55}\n.lcflow .cline .cn{flex:0 0 52px;text-align:right;padding-right:10px;color:var(--faint);user-select:none}\n.lcflow .cline .cc{white-space:pre;padding-right:12px}\n.lcflow .cline.hl{background:rgba(219,143,43,.14)}\n.lcflow [data-f=overlay]{position:fixed;inset:0;background:rgba(0,0,0,.72);display:none;align-items:center;\n  justify-content:center;z-index:40;cursor:zoom-out}\n.lcflow [data-f=overlay] img{max-width:92vw;max-height:88vh;border-radius:8px}\n@media (max-width:820px){.lcflow [data-f=code]{width:100%}}\n/* ---- overview infographic ---- */\n.lcflow .ic{width:18px;height:18px;flex:0 0 18px;color:var(--sc,var(--acc))}\n.lcflow .ov-banner{margin:18px 0 6px;padding:12px 16px;border-radius:10px;background:var(--panel);border:1px solid var(--line);\n  color:var(--fg);font-size:16px;font-weight:650;letter-spacing:-.01em}\n.lcflow .ov-src{font-size:12.5px;color:var(--mut);margin-bottom:14px}\n.lcflow .ov-src .warn{color:var(--high);font-weight:600}\n.lcflow .ov-sec{--sc:#2f6fdb;border:1px solid var(--line);border-radius:12px;background:var(--panel);margin:12px 0;overflow:hidden}\n.lcflow .ov-sec-h{display:flex;flex-wrap:wrap;align-items:baseline;gap:10px;padding:9px 14px;color:var(--fg);\n  border-bottom:1px solid var(--line);box-shadow:inset 3px 0 0 var(--sc)}\n.lcflow .ov-sec-h b{font-size:13.5px;font-weight:650}\n.lcflow .ov-sec-h span{font-size:12.5px;color:var(--mut)}\n.lcflow .ov-sec-h small{margin-left:auto;font-size:11.5px;color:var(--faint)}\n.lcflow .ov-flow{display:flex;flex-wrap:wrap;align-items:stretch;gap:8px;padding:12px}\n.lcflow .ov-stage{flex:1 1 220px;max-width:360px;border:1px solid var(--line);border-top:4px solid var(--sc);border-radius:10px;\n  padding:10px 11px;background:var(--card);cursor:pointer}\n.lcflow .ov-stage:hover{border-color:var(--sc)}\n.lcflow .ov-sh{display:flex;align-items:center;gap:7px;margin-bottom:7px}\n.lcflow .ov-n{flex:0 0 24px;height:24px;border-radius:50%;background:var(--sc);color:#fff;font-weight:800;font-size:12.5px;\n  display:flex;align-items:center;justify-content:center}\n.lcflow .ov-sh b{font-size:13.5px;line-height:1.25}\n.lcflow .ov-item{display:flex;gap:8px;align-items:flex-start;padding:4px 2px;font-size:12.8px;line-height:1.35;border-radius:6px;cursor:pointer}\n.lcflow .ov-item:hover{background:rgba(124,116,240,.08)}\n.lcflow .ov-branches{display:flex;flex-wrap:wrap;gap:6px;align-items:stretch;margin-top:6px}\n.lcflow .ov-branch{flex:1 1 140px;border:1px dashed var(--sc);border-radius:8px;padding:6px 7px}\n.lcflow .ov-bl{font-size:11.5px;font-weight:700;color:var(--sc);text-transform:uppercase;margin-bottom:3px}\n.lcflow .ov-or{align-self:center;font-size:11px;font-weight:800;color:var(--mut)}\n.lcflow .ov-arrow{flex:0 0 auto;align-self:center;display:flex;flex-direction:column;align-items:center;color:var(--mut);\n  font-size:20px;line-height:1;min-width:34px}\n.lcflow .ov-arrow small{font-size:10.5px;max-width:90px;text-align:center;line-height:1.2;margin-top:2px}\n.lcflow .ov-arrow.alt{color:var(--purple)}\n.lcflow .ov-down{text-align:center;color:var(--mut);font-size:20px;line-height:1}\n.lcflow .unv{border-style:dashed!important;opacity:.85}\n.lcflow .unv::after{content:\" \u26a0\";color:var(--high);font-size:11px}\n.lcflow .ov-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:12px;margin:12px 0}\n.lcflow .ov-box{border:1px solid var(--line);border-radius:12px;background:var(--panel);padding:10px 12px}\n.lcflow .ov-box h3{margin:0 0 8px;font-size:12.5px;text-transform:uppercase;letter-spacing:.4px;color:var(--mut)}\n.lcflow .ov-box.notes{border-color:var(--crit)}\n.lcflow .ov-box.notes h3{color:var(--crit)}\n.lcflow .ov-row{display:flex;gap:8px;align-items:flex-start;padding:4px 0;font-size:12.8px;border-top:1px solid var(--line);cursor:pointer}\n.lcflow .ov-row:first-of-type{border-top:0}\n.lcflow .ov-row code{font-size:12px;overflow-wrap:anywhere}\n.lcflow .ov-row>div{min-width:0}\n.lcflow .ov-legend{display:flex;flex-wrap:wrap;gap:10px 16px;font-size:12px;color:var(--mut)}\n.lcflow .ov-legend span{display:inline-flex;gap:6px;align-items:center}\n.lcflow .ov-chain{display:flex;flex-wrap:wrap;gap:6px;align-items:center;justify-content:center;margin:14px 0 6px;\n  padding:9px 12px;border-radius:10px;border:1px solid var(--line);background:var(--panel);font-size:13px;font-weight:600}\n.lcflow .ov-chain i{font-style:normal;color:var(--mut)}\n.lcflow details.details{margin-top:22px;border-top:1px solid var(--line);padding-top:6px}\n.lcflow details.details>summary{cursor:pointer;font-size:15px;font-weight:700;padding:8px 0}";
var SKELETON = "  <h1 data-f=\"title\"></h1>\n  <div class=\"meta\" data-f=\"subtitle\"></div>\n  <div class=\"stats\" data-f=\"stats\"></div>\n\n  <section data-f=\"overview\" data-g=\"fl-overview\"></section>\n\n  <details class=\"details\" data-f=\"details\">\n  <summary data-g=\"fl-details\">Details \u2014 technical view (story lanes, table timeline, every step + code)</summary>\n  <h2 data-g=\"fl-story\">Story</h2>\n  <div class=\"lanes\"><div data-f=\"lanes\" class=\"lanes-grid\"></div></div>\n\n  <h2 data-g=\"fl-timeline\">Tables</h2>\n  <div class=\"toolbar\"><label class=\"chk\"><input type=\"checkbox\" data-f=\"wonly\" checked> only written tables</label></div>\n  <div data-f=\"timeline\"></div>\n\n  <h2 data-g=\"fl-steps\">Steps</h2>\n  <div class=\"toolbar\">\n    <input data-f=\"q\" type=\"search\" placeholder=\"\ud83d\udd0e step text, table, file\u2026\" data-g=\"search\">\n    <label class=\"chk\"><input type=\"checkbox\" data-f=\"showexits\"> show exits</label>\n  </div>\n  <div data-f=\"steps\"></div>\n  </details>\n<svg width=\"0\" height=\"0\" style=\"position:absolute\" aria-hidden=\"true\">\n <defs>\n  <symbol id=\"i-database\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><ellipse cx=\"12\" cy=\"5\" rx=\"8\" ry=\"3\"/><path d=\"M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5\"/><path d=\"M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3\"/></symbol>\n  <symbol id=\"i-upload\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"M12 16V4\"/><path d=\"M7 9l5-5 5 5\"/><path d=\"M4 16v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3\"/></symbol>\n  <symbol id=\"i-file\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z\"/><path d=\"M14 3v6h6\"/><path d=\"M8 13h8M8 17h6\"/></symbol>\n  <symbol id=\"i-gear\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><circle cx=\"12\" cy=\"12\" r=\"3\"/><path d=\"M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M4.9 19.1L7 17M17 7l2.1-2.1\"/></symbol>\n  <symbol id=\"i-task\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><rect x=\"3\" y=\"3\" width=\"18\" height=\"18\" rx=\"3\"/><path d=\"M8 12l3 3 5-6\"/></symbol>\n  <symbol id=\"i-clock\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><circle cx=\"12\" cy=\"12\" r=\"9\"/><path d=\"M12 7v5l3 2\"/></symbol>\n  <symbol id=\"i-api\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><circle cx=\"12\" cy=\"12\" r=\"9\"/><path d=\"M3 12h18\"/><path d=\"M12 3c2.5 2.7 2.5 15.3 0 18M12 3c-2.5 2.7-2.5 15.3 0 18\"/></symbol>\n  <symbol id=\"i-sheet\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><rect x=\"3\" y=\"4\" width=\"18\" height=\"16\" rx=\"2\"/><path d=\"M3 10h18M3 15h18M9 4v16\"/></symbol>\n  <symbol id=\"i-user\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><circle cx=\"12\" cy=\"8\" r=\"4\"/><path d=\"M4 21c0-4 3.6-7 8-7s8 3 8 7\"/></symbol>\n  <symbol id=\"i-shield\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z\"/></symbol>\n  <symbol id=\"i-filter\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"M3 4h18l-7 9v6l-4 2v-8z\"/></symbol>\n  <symbol id=\"i-search\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><circle cx=\"11\" cy=\"11\" r=\"7\"/><path d=\"M20 20l-4-4\"/></symbol>\n  <symbol id=\"i-chart\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"M4 20V10M10 20V4M16 20v-7M22 20H2\"/></symbol>\n  <symbol id=\"i-mail\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><rect x=\"3\" y=\"5\" width=\"18\" height=\"14\" rx=\"2\"/><path d=\"M3 7l9 6 9-6\"/></symbol>\n  <symbol id=\"i-warning\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"M12 3l10 18H2z\"/><path d=\"M12 10v4M12 17v.5\"/></symbol>\n  <symbol id=\"i-link\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"M10 14a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-1 1\"/><path d=\"M14 10a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l1-1\"/></symbol>\n </defs>\n</svg>\n<div data-f=\"code\"></div>\n<div data-f=\"overlay\"><img data-f=\"overlayimg\" alt=\"screenshot\"></div>\n";

function render(R, D) {
if (!document.getElementById("lcflow-css")) {          // one stylesheet per page, scoped to .lcflow
  var st = document.createElement("style"); st.id = "lcflow-css"; st.textContent = CSS; document.head.appendChild(st);
}
R.classList.add("lcflow");
R.innerHTML = SKELETON;
function q(name) { return R.querySelector('[data-f="' + name + '"]'); }
function byId(id) { return R.querySelector('[id="' + String(id).replace(/["\\]/g, "") + '"]'); }

var MARKERS={read:"R",write:"W",external:"→",async:"⇢",cache:"$",call:"call",exit:"⛔"};
function esc(s){return (s==null?"":""+s).replace(/[&<>"]/g,function(c){
  return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c];});}
function fmt(v){return Array.isArray(v)?"["+v.map(fmt).join(", ")+"]":""+v;}
function fmtObj(o){return Object.keys(o).map(function(k){return k+": "+fmt(o[k]);}).join(", ");}
function cut(s,n){return s.length>n?s.slice(0,n-1)+"…":s;}
function hopById(id){var out=null;(D.flow.hops||[]).forEach(function(h){if(h.id===id)out=h;});return out;}

var META={};
function indexSteps(steps,repo){(steps||[]).forEach(function(s){
  if(s.id)META[s.id]={repo:repo,loc:s.loc||""};
  indexSteps(s.children||[],repo);});}
function indexAll(){                    // run on every render: in served mode the data arrives later
  META={};
  indexSteps((D.flow.steps)||[],D.flow.origin||"");
  (D.flow.hops||[]).forEach(function(h){indexSteps(h.steps||[],h.repo||"");});
}

function headInfo(){
  var e=D.flow.entry||{}, meta=D.flow.repo_meta||{};
  q("title").textContent="FLOW "+(e.kind||"")+" "+(e.route||"")+" → "+(e.handler||"");
  var sub=esc(D.flow.origin||"")+" · "+esc((meta.commit||"").slice(0,8)||"no commit");
  if(meta.dirty) sub+=" · <span class=\"badge red\">dirty</span>";
  q("subtitle").innerHTML=sub;
  var steps=0;
  for(var k in META) steps++;
  var cuts=0;(D.story||[]).forEach(function(p){cuts+=p.cuts||0;});
  q("stats").innerHTML="<span><b>"+steps+"</b> steps</span>"
    +"<span><b>"+((D.flow.hops||[]).length)+"</b> hops</span>"
    +"<span data-g=\"fl-cut\"><b>"+cuts+"</b> ✂ cuts</span>";
}

function phaseChip(t){
  var ops=t.ops||[], rw=ops.indexOf("R")>=0&&ops.indexOf("W")>=0;
  var cls=rw?"rw":(ops.indexOf("W")>=0?"w":"r"), label=rw?"RW":(ops.indexOf("W")>=0?"W":"R");
  return "<span class=\"tchip "+cls+"\">"+esc(label+" "+t.table)+"</span>";
}
function cardHTML(p){
  var h="<div class=\"phead\">"+esc(p.title)+"</div>";
  if(p.alt) h+="<span class=\"badge alt\" data-g=\"fl-alt\">"+esc(cut("⑂ "+(p.alt.branch||""),80))+"</span>";
  if(p.when&&p.when.length)
    h+="<div class=\"when\" data-g=\"fl-when\">"+esc(cut(p.when.join(" › "),120))+"</div>";
  var tables=(p.tables||[]).map(phaseChip).join("");
  if(tables) h+="<div class=\"chips\">"+tables+"</div>";
  var ext=(p.externals||[]).map(function(x){return "<span class=\"tchip ext\">→ "+esc(x)+"</span>";}).join("");
  if(ext) h+="<div class=\"chips\">"+ext+"</div>";
  if(p.cuts) h+="<div class=\"cut\" data-g=\"fl-cut\">✂ "+p.cuts+"</div>";
  if(p.candidates&&p.candidates.length){
    var exp=p.candidates.filter(function(c){return c.expanded;})[0];
    var rest=p.candidates.filter(function(c){return !c.expanded;});
    var s=exp?"★ "+esc(exp.route):"";
    if(rest.length){
      s+=(s?" · ":"")+"also: "+rest.slice(0,2).map(function(c){return esc(c.route);}).join(", ")
        +(rest.length>2?" +"+(rest.length-2):"");
    }
    h+="<div class=\"cands\" data-g=\"fl-hop-table\">"+s+"</div>";
  }
  (p.screens||[]).forEach(function(src){
    h+="<img class=\"shot\" src=\""+esc(src)+"\" alt=\"screenshot\" data-full=\""+esc(src)+"\">";});
  return h;
}
function storyView(){
  var lanes=[];
  (D.story||[]).forEach(function(p){if(lanes.indexOf(p.repo)<0)lanes.push(p.repo);});
  if(!lanes.length)lanes.push(D.flow.origin||"");
  var out="";var i=0;var prevPhase=null;
  (D.story||[]).forEach(function(p){
    if(i>0){
      var via=(p.kind==="table"?"⏱ later · ":"")+(p.via||p.kind||"");
      var alt=p.alt&&prevPhase&&prevPhase.alt&&p.alt.group===prevPhase.alt.group;
      var g=p.kind==="table"?"fl-hop-table":((p.kind==="http"||p.kind==="celery-hop")?"fl-hop-http":"");
      out+="<div class=\"arrow"+(alt?" alt":"")+"\" style=\"grid-column:1/-1\""
        +(g&&!alt?" data-g=\""+g+"\"":"")+">"+(alt?"⑂ or · ":"↓ ")+esc(via)+"</div>";
    }
    out+="<div class=\"pcard\" style=\"grid-column:"+(lanes.indexOf(p.repo)+1)+"\" data-phase=\""
      +esc(p.id)+"\">"+cardHTML(p)+"</div>";
    prevPhase=p;
    i++;
  });
  q("lanes").style.gridTemplateColumns="repeat("+lanes.length+",minmax(240px,1fr))";
  q("lanes").innerHTML=lanes.map(function(r){
    return "<div class=\"lane-head\" data-g=\"fl-lane\">"+esc(r)+"</div>";}).join("")+out;
}

function timelineView(){
  var only=q("wonly").checked, h="";
  (D.timeline||[]).forEach(function(t){
    if(only&&!t.written)return;
    var chips=(t.events||[]).map(function(e){
      var text=e.op+" "+e.repo+" "+e.step
        +(e.set?" set{"+fmtObj(e.set)+"}":"")
        +(e.where?" where{"+fmtObj(e.where)+"}":"")
        +(e.where_not?" not{"+fmtObj(e.where_not)+"}":"");
      var op=e.maybe?e.op+"?":e.op;
      return "<button class=\"ev"+(e.maybe?" maybe":"")+"\" data-step=\""+esc(e.step)+"\""
        +(e.maybe?" data-g=\"fl-maybe\"":"")+"><span class=\"op\">"+esc(op)
        +"</span> "+esc(text.slice(e.op.length))+"</button>";
    }).join("");
    h+="<div class=\"trow\"><span class=\"tname\">"+esc(t.table)+"</span>"+chips+"</div>";
  });
  q("timeline").innerHTML=h||"<div class=\"none\">no table touches</div>";
}

function filterPhase(steps,id){
  var out=[];
  (steps||[]).forEach(function(s){
    if(D.step_phase[s.id]===id)out.push({step:s,children:filterPhase(s.children||[],id)});
    else out=out.concat(filterPhase(s.children||[],id));
  });
  return out;
}
function stepText(s){
  var m=MARKERS[s.kind]||"";
  var h="<span class=\"mk\">"+esc(m)+"</span>"+esc(s.text||"");
  if(s.set)h+=" <span class=\"kv\">set{"+esc(fmtObj(s.set))+"}</span>";
  if(s.where)h+=" <span class=\"kv\">where{"+esc(fmtObj(s.where))+"}</span>";
  if(s.where_not)h+=" <span class=\"kv\">not{"+esc(fmtObj(s.where_not))+"}</span>";
  if(s.ref)h+=" <a href=\"#\" class=\"refLink\" data-g=\"fl-ref\" data-ref=\""+esc(s.ref)+"\">(see "+esc(s.ref)+")</a>";
  if(s.truncated)h+=" <span class=\"badge amber\" data-g=\"fl-cut\">✂ not followed</span>";
  if(s.boundary){
    var first=(s.children||[])[0], pid=first?D.step_phase[first.id]:null;
    if(pid)h+=" <a href=\"#\" class=\"phLink\" data-phase=\""+esc(pid)+"\">═ "+esc(s.boundary)+" → "+esc(pid)+"</a>";
  }
  if(s.loc)h+=" <span class=\"loc\">"+esc(s.loc)+"</span>";
  return h;
}
function stepList(nodes,repo){
  var h="",prev=[];
  // drop hidden exits BEFORE placing guard headers, so a guard never dangles with nothing under it
  nodes.filter(function(n){return SHOW_EXITS||n.step.kind!=="exit";}).forEach(function(n){
    var s=n.step, guards=s.guards||[];
    guards.forEach(function(g){if(prev.indexOf(g)<0)h+="<li class=\"guard\" data-g=\"fl-guard\">? "+esc(g)+"</li>";});
    prev=guards;
    var hay=[s.text||"",s.table||"",s.model||"",s.loc||""].join(" ").toLowerCase();
    h+="<li class=\"step"+(s.kind==="exit"?" exit":"")+"\" id=\"step-"+esc(String(s.id).replace(/\./g,"_"))
      +"\" data-step=\""+esc(s.id)+"\" data-repo=\""+esc(repo)+"\" data-loc=\""+esc(s.loc||"")
      +"\" data-hay=\""+esc(hay)+"\">"+stepText(s)+"</li>";
    if(n.children&&n.children.length)h+="<ul>"+stepList(n.children,repo)+"</ul>";
  });
  return h;
}
function stepsView(){
  var h="";
  (D.story||[]).forEach(function(p,i){
    var hop=p.hop?hopById(p.hop):null;
    var src=p.hop?((hop&&hop.steps)||[]):(D.flow.steps||[]);
    var nodes=filterPhase(src,p.id);
    h+="<details class=\"phase\" id=\"steps-"+esc(p.id)+"\""+(i===0?" open":"")+">"
      +"<summary data-g=\"fl-steps\">"+esc(p.id+" · "+p.title)+"</summary>";
    h+=nodes.length?"<ul class=\"tree\">"+stepList(nodes,p.repo)+"</ul>":"<div class=\"none\" style=\"padding:6px 14px 12px\">no steps</div>";
    h+="</details>";
  });
  q("steps").innerHTML=h;
}

function openSource(id){
  var m=META[id]; if(!m)return;
  var panel=q("code"), loc=m.loc||"";
  var src=(D.sources||{})[m.repo+":"+loc];
  var h="<div class=\"codetop\"><span class=\"mono\">"+esc(m.repo+":"+loc)+"</span>"
    +"<button id=\"codeclose\">✕</button></div>";
  if(src&&src.found){
    h+="<div class=\"codebox mono\">";
    (src.lines||[]).forEach(function(ln,k){
      var n=src.start+k;
      h+="<div class=\"cline"+(n===src.line?" hl":"")+"\"><span class=\"cn\">"+n
        +"</span><span class=\"cc\">"+(esc(ln)||" ")+"</span></div>";
    });
    h+="</div>";
  }else h+="<div class=\"none\" style=\"padding:10px 12px\">source not available</div>";
  panel.innerHTML=h; panel.style.display="block";
  byId("codeclose").onclick=function(){panel.style.display="none";};
}

function reveal(id){
  var el=byId("step-"+String(id).replace(/\./g,"_"));
  if(!el)return;
  var d=el.closest("details");
  while(d){d.open=true;d=d.parentElement?d.parentElement.closest("details"):null;}
  el.scrollIntoView({behavior:"smooth",block:"center"});
  el.classList.add("flash");
  setTimeout(function(){el.classList.remove("flash");},1200);
  openSource(id);
}
function search(){
  var q=q("q").value.trim().toLowerCase();
  var els=R.querySelectorAll("li.step");
  [].forEach.call(els,function(el){el.classList.remove("hit");});
  if(!q)return;
  [].forEach.call(els,function(el){
    if((el.getAttribute("data-hay")||"").indexOf(q)>=0){
      el.classList.add("hit");
      var d=el.closest("details"); if(d)d.open=true;
    }
  });
}

q("lanes").addEventListener("click",function(ev){
  var img=ev.target.closest?ev.target.closest(".shot"):null;
  if(img){
    ev.preventDefault();ev.stopPropagation();
    q("overlayimg").src=img.getAttribute("data-full");
    q("overlay").style.display="flex";
    return;
  }
  var card=ev.target.closest?ev.target.closest(".pcard"):null;
  if(!card)return;
  var id=card.getAttribute("data-phase");
  var d=byId("steps-"+id);
  if(d){d.open=true;d.scrollIntoView({behavior:"smooth",block:"start"});}
});
q("overlay").addEventListener("click",function(){
  this.style.display="none";q("overlayimg").src="";
});
q("timeline").addEventListener("click",function(ev){
  var b=ev.target.closest?ev.target.closest(".ev"):null;
  if(b)reveal(b.getAttribute("data-step"));
});
q("steps").addEventListener("click",function(ev){
  var ref=ev.target.closest?ev.target.closest(".refLink"):null;
  if(ref){ev.preventDefault();reveal(ref.getAttribute("data-ref"));return;}
  var ph=ev.target.closest?ev.target.closest(".phLink"):null;
  if(ph){
    ev.preventDefault();
    var d=byId("steps-"+ph.getAttribute("data-phase"));
    if(d){d.open=true;d.scrollIntoView({behavior:"smooth",block:"start"});}
    return;
  }
  var li=ev.target.closest?ev.target.closest("li.step"):null;
  if(li)openSource(li.getAttribute("data-step"));
});
q("q").addEventListener("input",search);
q("wonly").addEventListener("change",timelineView);
q("showexits").addEventListener("change",function(){
  SHOW_EXITS=this.checked;
  var open=[].map.call(R.querySelectorAll("details.phase[open]"),function(d){return d.id;});
  stepsView();
  open.forEach(function(id){var d=byId(id);if(d)d.open=true;});
  search();
});

// ---- overview: the narrative (Claude-explained or facts-only) drawn as an infographic ----
var ICON_NAMES=["database","upload","file","gear","task","clock","api","sheet","user","shield","filter","search","chart","mail","warning","link"];
var SEC_COLORS=["#2f6fdb","#1f9d55","#c27c00","#7c4dff","#d1453b","#0f9aa8"];
function icon(n){return '<svg class="ic" aria-hidden="true"><use href="#i-'+(ICON_NAMES.indexOf(n)>=0?n:"gear")+'"/></svg>';}
function refAttr(el){var r=(el&&el.refs||[])[0];return r?' data-ref="'+esc(r)+'"':'';}
function unv(el){return el&&el.unverified?' unv" data-g="fl-unverified':'';}
function ovItem(it){return '<div class="ov-item'+unv(it)+'"'+refAttr(it)+'>'+icon(it.icon)+'<span>'+esc(it.text)+'</span></div>';}
function ovStage(st){
  var h='<div class="ov-stage'+unv(st)+'"'+refAttr(st)+'><div class="ov-sh"><span class="ov-n">'+esc(st.n)+'</span>'
    +icon(st.icon)+'<b>'+esc(st.title)+'</b></div>';
  (st.items||[]).forEach(function(it){h+=ovItem(it);});
  if((st.branches||[]).length){
    h+='<div class="ov-branches">';
    st.branches.forEach(function(b,i){
      if(i)h+='<span class="ov-or" data-g="fl-branch">or</span>';
      h+='<div class="ov-branch"><div class="ov-bl">'+esc(b.label)+'</div>';
      (b.items||[]).forEach(function(it){h+=ovItem(it);});
      h+='</div>';
    });
    h+='</div>';
  }
  return h+'</div>';
}
function overviewView(){
  var N=D.narrative||{}, M=D.narrative_meta||{}, used={};
  function mark(el){if(el&&el.icon)used[el.icon]=1;}
  var h='<div class="ov-banner">'+esc(N.title||"")+'</div>';
  if(M.source&&M.source!=="facts"){
    var st=M.stats||{};
    h+='<div class="ov-src" data-g="fl-source">Explained by Claude · '+esc(M.source.replace("claude:",""))
      +' · grounded in '+esc(st.refs_kept||0)+' step refs'
      +(st.unverified?' · <span class="warn">⚠ '+esc(st.unverified)+' unverified</span>':'')+'</div>';
  }else{
    h+='<div class="ov-src" data-g="fl-source">Facts only — Claude can add a plain-language explanation: <code>lenscheck flow --explain</code>, or <i>Explain with Claude</i> in <code>lenscheck serve</code></div>';
  }
  (N.sections||[]).forEach(function(sec,si){
    if(si)h+='<div class="ov-down">↓</div>';
    h+='<section class="ov-sec" style="--sc:'+SEC_COLORS[si%SEC_COLORS.length]+'"><div class="ov-sec-h"><b>'+esc(sec.title)+'</b>'
      +'<span>'+esc(sec.subtitle||"")+'</span><small>'+esc(sec.repo||"")+'</small></div><div class="ov-flow">';
    (sec.stages||[]).forEach(function(st,i){
      mark(st);(st.items||[]).forEach(mark);(st.branches||[]).forEach(function(b){(b.items||[]).forEach(mark);});
      if(i){
        var lbl=(sec.stages[i-1].next_label||""), alt=lbl.indexOf("⑂")===0;
        h+='<div class="ov-arrow'+(alt?' alt" data-g="fl-alt':'')+'"><span>'+(alt?'⑂':'→')+'</span><small>'+esc(alt?lbl.replace("⑂","").trim():lbl)+'</small></div>';
      }
      h+=ovStage(st);
    });
    h+='</div></section>';
  });
  var boxes='';
  if((N.modules||[]).length){
    boxes+='<div class="ov-box"><h3>Supporting modules</h3>';
    N.modules.forEach(function(m){boxes+='<div class="ov-row'+unv(m)+'"'+refAttr(m)+'>'+icon("gear")+'<div><b>'+esc(m.name)+'</b> <code>'+esc(m.file)+'</code><br>'+esc(m.purpose)+'</div></div>';});
    boxes+='</div>';
  }
  if((N.notes||[]).length){
    boxes+='<div class="ov-box notes" data-g="fl-notes"><h3>Important notes</h3>';
    N.notes.forEach(function(n){boxes+='<div class="ov-row'+unv(n)+'"'+refAttr(n)+'>'+icon("warning")+'<div>'+esc(n.text)+'</div></div>';});
    boxes+='</div>';
  }
  if((N.tables||[]).length){
    boxes+='<div class="ov-box"><h3>Tables · lifecycle</h3>';
    N.tables.forEach(function(t){boxes+='<div class="ov-row'+unv(t)+'"'+refAttr(t)+'>'+icon("database")+'<div><code>'+esc(t.table)+'</code><br>'+esc(t.story)+'</div></div>';});
    boxes+='</div>';
  }
  if((N.key_files||[]).length){
    boxes+='<div class="ov-box"><h3>Key files</h3>';
    N.key_files.forEach(function(k){boxes+='<div class="ov-row">'+icon("file")+'<div><code>'+esc(k.file)+'</code>'+(k.purpose?' — '+esc(k.purpose):'')+'</div></div>';});
    boxes+='</div>';
  }
  var names=Object.keys(used).sort();
  if(names.length){
    boxes+='<div class="ov-box"><h3>Legend</h3><div class="ov-legend">'
      +names.map(function(n){return '<span>'+icon(n)+esc(n)+'</span>';}).join("")+'</div></div>';
  }
  if(boxes)h+='<div class="ov-grid">'+boxes+'</div>';
  if((N.one_liner||[]).length){
    h+='<div class="ov-chain">'+N.one_liner.map(function(s){return '<span>'+esc(s)+'</span>';}).join('<i>→</i>')+'</div>';
  }
  q("overview").innerHTML=h;
}
q("overview").addEventListener("click",function(ev){
  var el=ev.target.closest?ev.target.closest("[data-ref]"):null;
  if(el){ev.stopPropagation();reveal(el.getAttribute("data-ref"));}
});



var SHOW_EXITS = q("showexits").checked;
indexAll(); headInfo(); overviewView(); storyView(); timelineView(); stepsView();
}

window.LCFlow = { render: render };
})();
