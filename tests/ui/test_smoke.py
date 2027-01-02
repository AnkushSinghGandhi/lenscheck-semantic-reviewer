"""The hosted dashboard in a real browser: every view loads with no JS error, Findings refreshes, a review's
drill-down buttons land on the right view, and a new commit shows as stale until Refresh.

Drives headless Chrome over the DevTools protocol against a dashboard on two local bare repos, with the real
job runner (child processes). Skipped when Chrome or `websockets` is missing."""
import asyncio
import hashlib
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from lenscheck.server import dashboard
from lenscheck.server import jobs as jobs_mod
from lenscheck.server import serve
from test_dashboard import _shop, _write
from test_sync import _base, _billing, _git, _policy, _remote

websockets = pytest.importorskip("websockets")
CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
pytestmark = pytest.mark.skipif(not CHROME, reason="no Chrome to drive")

VIEWS = ["overview", "prs", "impact", "audit", "tracked", "shared", "pii", "inv", "flow", "map", "crossrepo",
         "alerts", "settings"]
INV = [{"id": "auth-before-write", "statement": "Authenticated access before any DB write", "severity": "critical",
        "baseline_exceptions": [], "confirmed": True}]


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def site(tmp_path, monkeypatch):
    """Two monitored repos (shop has a `feat` branch adding an open delete), refreshed, served hosted."""
    remotes, clones, out = tmp_path / "remotes", tmp_path / "clones", tmp_path / "dash"
    shop, bare = _remote(remotes, "acme/shop", _shop)
    _remote(remotes, "acme/billing", _billing)
    _write(shop, ".lenscheck/invariants.json", json.dumps(INV))
    _git(shop, "add", "-A")
    _git(shop, "commit", "-qm", "team rules")
    _git(shop, "push", "-q", str(bare), "main")
    _git(shop, "checkout", "-q", "-b", "feat")
    _write(shop, "orders/views.py", "from .models import Order\ndef create(request):\n"
           "    Order.objects.create(email=request.POST['email'])\n"
           "def cancel(request):\n    Order.objects.filter(email=request.POST['email']).delete()\n")
    _write(shop, "urls.py", "from django.urls import path\nfrom orders import views\n"
           "urlpatterns = [path('orders/', views.create), path('orders/cancel/', views.cancel)]\n")
    _git(shop, "add", "-A")
    _git(shop, "commit", "-qm", "cancel orders")
    _git(shop, "push", "-q", str(bare), "feat")
    _git(shop, "checkout", "-q", "main")
    monkeypatch.setenv("LENSCHECK_GIT_BASE", _base(remotes))
    policy = _policy(tmp_path / "policy.json", ["acme/shop", "acme/billing"])
    out.mkdir()
    dashboard.refresh_monitored(policy, str(clones), str(out))
    cfg = {"repo": "", "invariants": "", "token": "", "allowed": [], "base_path": "", "preload": {}, "demos": {},
           "demo_dir": "", "dashboard_dir": str(out), "app": "dashboard", "local_owner": True, "policy": policy,
           "policy_default": False, "policy_http": None, "policy_ttl": 60, "clone_dir": str(clones),
           "allowed_orgs": ["acme"], "pii_groups": [], "admin_groups": [], "trust_proxy": False}
    ctx = {"clone_dir": str(clones), "allowed_orgs": ["acme"], "timeout": 300, "policy": policy, "out": str(out)}
    cfg["jobs"] = jobs_mod.Jobs(jobs_mod.Store(str(out / "results")), ctx)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.make_handler(cfg))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield {"url": f"http://127.0.0.1:{httpd.server_address[1]}", "shop": shop, "bare": bare, "out": out}
    httpd.shutdown()


class Browser:
    """Just enough of the DevTools protocol: evaluate, wait for a condition, collect uncaught errors."""

    def __init__(self, ws):
        self.ws, self.n, self.errors = ws, 0, []

    async def call(self, method, **params):
        self.n += 1
        i = self.n
        await self.ws.send(json.dumps({"id": i, "method": method, "params": params}))
        while True:
            m = json.loads(await self.ws.recv())
            if m.get("method") == "Runtime.exceptionThrown":
                self.errors.append(m["params"]["exceptionDetails"].get("exception", {}).get("description", "?")[:300])
            if m.get("id") == i:
                return m.get("result", {})

    async def js(self, expr):
        r = await self.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in r:
            raise AssertionError(f"{expr!r} threw: {r['exceptionDetails'].get('text')}")
        return r.get("result", {}).get("value")

    async def wait(self, expr, secs=120):
        for _ in range(secs * 4):
            if await self.js(f"!!({expr})"):
                return
            await asyncio.sleep(0.25)
        seen = await self.js("(document.querySelector('main section:not([hidden])')||document.body).innerText.slice(0,800)")
        raise AssertionError(f"timed out waiting for {expr}; the page shows:\n{seen}\nJS errors: {self.errors}")

    async def go(self, url):
        await self.call("Page.navigate", url=url)
        await self.wait("document.readyState==='complete'", 20)


@pytest.fixture
def chrome(tmp_path):
    port = _free_port()
    proc = subprocess.Popen([CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", f"--remote-debugging-port={port}",
                             f"--user-data-dir={tmp_path / 'chrome'}", "--window-size=1300,1000", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    page = None
    for _ in range(80):
        try:
            page = next(t for t in json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json")) if t["type"] == "page")
            break
        except Exception:
            time.sleep(0.25)
    if page is None:
        proc.kill()
        pytest.skip("Chrome did not start")
    yield page["webSocketDebuggerUrl"]
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()


def test_overview_filters_and_mobile_navigation(site, chrome):
    """Filtering the ranking leaves totals alone. Picking a result scopes the whole dashboard."""
    async def run():
        async with websockets.connect(chrome, max_size=None) as ws:
            b = Browser(ws)
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            await b.go(site["url"] + "/dashboard#overview")
            await b.wait("document.querySelectorAll('#scoreboard .scope-link').length===2", 20)
            # A missing SVG symbol leaves a blank button or metric without raising a browser error.
            assert await b.js("""[...document.querySelectorAll('.nav-item .ico, #tiles .ico, .lensmark')]
                .filter(svg=>svg.clientWidth).every(svg=>svg.getBBox().width>0)""")
            totals = "document.querySelector('#tiles').innerText"
            before = await b.js(totals)
            assert "No comparison" in before
            query = ("(value=>{const q=document.getElementById('scoreSearch');"
                     "q.value=value;q.dispatchEvent(new Event('input'))})")
            await b.js(query + "('missing')")
            assert "No matches" in await b.js("document.querySelector('#scoreboard').innerText")
            await b.js(query + "('SHOp')")
            assert await b.js("document.querySelectorAll('#scoreboard .scope-link').length") == 1
            assert await b.js(totals) == before
            await b.js("document.querySelector('#scoreboard .scope-link').click()")
            assert "shop" in await b.js("new URLSearchParams(location.search).get('repo')")
            assert await b.js("document.querySelector('#scoreTitle').innerText") == "Risk by app"
            assert not await b.js("document.getElementById('scoreSearch').value")

            await b.call("Emulation.setDeviceMetricsOverride", width=375, height=800, deviceScaleFactor=1, mobile=True)
            await b.wait("document.getElementById('sectionsBtn').offsetWidth>0", 5)
            assert await b.js("document.documentElement.scrollWidth===document.documentElement.clientWidth")
            await b.js("document.getElementById('sectionsBtn').click()")
            assert await b.js("document.querySelector('.side').offsetWidth>0")
            await b.js("document.querySelector('[data-s=pii]').click()")
            await b.wait("!document.getElementById('s-pii').hidden", 5)
            assert not await b.js("document.querySelector('.side').offsetWidth")
            assert b.errors == [], b.errors

    asyncio.run(run())


def test_the_dashboard_in_a_browser(site, chrome, monkeypatch):
    monkeypatch.setattr(jobs_mod, "FORCE_EVERY", 0)             # this test presses Refresh twice in a minute

    async def run():
        async with websockets.connect(chrome, max_size=None) as ws:
            b = Browser(ws)
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            base = site["url"] + "/dashboard"
            await b.go(base)
            await b.wait("document.querySelector('.side .nav-item.hosted:not([hidden])')", 20)

            # every view mounts with no JS error
            for v in VIEWS:
                await b.js(f"location.hash='{v}'")
                await b.wait(f"!document.getElementById('s-{v}').hidden", 10)
            await asyncio.sleep(1)
            assert b.errors == [], b.errors
            # the old Repositories page lives in the Overview now; its link still lands somewhere
            await b.js("location.hash='repos'")
            await b.wait("!document.getElementById('s-overview').hidden", 10)

            # the review of feat against main, and its drill-downs
            await b.js("location.hash='impact?repo=acme/shop&base=main&head=feat'")
            await b.wait("document.querySelector('#impactRoot .verdict .big')", 180)
            assert await b.js("!!document.querySelector('#impactRoot .verdict .sev.crit')")      # the verdict's severity
            # a change opens into its graph, its lines in the diff and where to look; the address keeps it open
            await b.js("document.querySelector('#impactRoot tr.ip-row .xbtn').click()")
            await b.wait("document.querySelector('#impactRoot .ip-detail svg.lc-graph')", 10)
            assert "f=orders" in await b.js("location.hash")
            tab = "[...document.querySelectorAll('#impactRoot .ip-detail .seg button')].find(t=>t.innerText==='%s').click()"
            await b.js(tab % "Diff")
            await b.wait("document.querySelector('#impactRoot .ip-detail .dline.add.hl')", 10)
            await b.js(tab % "Where to look")
            await b.js("document.querySelector('#impactRoot .ip-detail .mv-fact.clk').click()")
            await b.wait("document.querySelector('#impactRoot .ip-detail .mv-snline.hl')", 60)     # its source, at head
            assert await b.js("!!document.querySelector('#impactRoot .difffile .fbadge[data-route]')")   # files changed
            await b.js("document.querySelector('#impactRoot tr.ip-row .xbtn').click()")                 # close it
            assert "f=" not in await b.js("location.hash")
            await b.js("document.querySelector('#impactRoot .fbadge[data-route]').click()")   # a file's badge opens its change
            await b.wait("document.querySelector('#impactRoot .ip-detail')", 10)
            assert "f=orders" in await b.js("location.hash")
            links = await b.js("Object.fromEntries([...document.querySelectorAll('#impactRoot .drill a')]"
                               ".map(a=>[a.innerText,a.getAttribute('href')]))")
            assert {"Map →", "Trace →", "Shared with →", "Rule →"} <= set(links), links
            head = await b.js("document.querySelector('#impactRoot .verdict').parentElement.querySelector('.sub').innerText")
            for label, view, ready in (("Map →", "map", "#mapRoot details.mv-ep[open]"),
                                       ("Trace →", "flow", "#flowRoot [data-f=title]"),
                                       ("Shared with →", "crossrepo", "#crossrepoRoot details.mv-app"),
                                       ("Rule →", "inv", "#invRoot [role=status]")):
                await b.js(f"location.hash={json.dumps(links[label])}")
                await b.wait(f"!document.getElementById('s-{view}').hidden", 10)
                await b.wait(f"document.querySelector('{ready}')", 180)
            assert "@" not in links["Map →"] and "branch=" in links["Map →"]      # at the reviewed commit
            assert not await b.js("!!document.querySelector('#s-flow .ip-others input')")   # Claude: local only
            assert head and b.errors == [], b.errors

            # Findings: add, see the rows, refresh
            await b.js("location.hash='audit?targets=acme/shop'")
            await b.wait("document.querySelector('#auditRoot tbody tr td code')", 180)
            await b.js("[...document.querySelectorAll('#auditRoot .au-row button')].find(x=>x.innerText==='Refresh').click()")
            await b.wait("document.querySelector('#auditRoot .au-row .st').innerText.includes('Fresh')", 180)

            # a new commit on main: once fetched the audit is stale, and Refresh brings it up to date
            _write(site["shop"], "NOTE.md", "a change")
            _git(site["shop"], "add", "-A")
            _git(site["shop"], "commit", "-qm", "note")
            _git(site["shop"], "push", "-q", str(site["bare"]), "main")
            new = _git(site["shop"], "rev-parse", "HEAD")
            await b.js("LCJobs.post({kind:'sync',repo:'acme/shop'})")
            await b.js("location.hash='overview'")
            await asyncio.sleep(3)
            await b.js("location.hash='audit?targets=acme/shop'")
            await b.wait("document.querySelector('#auditRoot .au-row .st').innerText.includes('Newer commit')", 60)
            await b.js("[...document.querySelectorAll('#auditRoot .au-row button')].find(x=>x.innerText==='Refresh').click()")
            await b.wait(f"document.querySelector('#auditRoot .au-row').innerText.includes('{new[:7]}')", 180)
            assert b.errors == [], b.errors

            # one repo picked in the top bar: a view opened without a repo opens on it, its default branch named
            await b.js("(()=>{const s=document.querySelector('#scopeSel');"
                       "s.value=[...s.options].find(o=>o.value.includes('shop')).value;s.dispatchEvent(new Event('change'))})()")
            picked = "(document.querySelector('%s input[list=auRepos]')||{}).value==='acme/shop'"
            await b.js("location.hash='map'")
            await b.wait(picked % "#mapRoot", 10)
            await b.wait("document.querySelector('#mapRoot input[aria-label=Branch]').placeholder==='default branch: main'", 30)
            for view, root in (("impact", "#impactRoot"), ("flow", "#flowRoot"), ("inv", "#invRoot")):
                await b.js(f"location.hash='{view}'")
                await b.wait(picked % root, 10)
            await b.js("location.hash='audit'")
            await b.wait("(document.querySelector('#auditRoot .au-row .repo')||{}).innerText==='acme/shop'", 10)
            await b.wait("document.querySelector('#auditRoot .au-row select').options[0].text==='default branch: main'", 30)
            assert b.errors == [], b.errors

    asyncio.run(run())


def test_the_dashboard_says_what_is_missing_or_still_building(site, chrome, monkeypatch):
    monkeypatch.setattr(jobs_mod, "DASHBOARD_EVERY", 0)
    data_file = site["out"] / "dashboard.json"
    status = "document.getElementById('dataStatus')"

    async def run():
        async with websockets.connect(chrome, max_size=None) as ws:
            b = Browser(ws)
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            await b.go(site["url"] + "/dashboard")
            await b.wait("!document.getElementById('s-overview').hidden", 20)
            await b.wait("!document.getElementById('ovRefresh').hidden", 20)
            assert await b.js(status + ".hidden")                       # everything read: nothing to say

            # a repo that couldn't be cloned and PRs that couldn't be read, with no token: said on every view
            data = json.loads(data_file.read_text())
            data["repos"][0]["error"] = "git clone failed: Authentication failed"
            data["repos"][1]["prs_error"] = "HTTPError: HTTP Error 404: Not Found"
            data["settings"]["github_token"] = False
            data_file.write_text(json.dumps(data))
            await b.go(site["url"] + "/dashboard?load=2#prs")                # a new document, not just a hash change
            await b.wait(status + ".innerText.includes('GITHUB_TOKEN')", 20)
            text = await b.js(status + ".innerText")
            assert "unknown, not zero" in text and "Couldn't read the PRs" in text, text
            assert await b.js("[..." + status + ".querySelectorAll('button')].map(x=>x.innerText)") == ["Refresh"]

            # no data yet: say so, build it from here, and the page loads it when it is done
            data_file.unlink()
            await b.go(site["url"] + "/dashboard?load=3")
            await b.wait(status + ".innerText.includes('No dashboard data yet')", 20)
            await b.js("[..." + status + ".querySelectorAll('button')].find(x=>x.innerText==='Build it now').click()")
            await b.wait(status + ".innerText.includes('Building the dashboard data')", 20)
            # the page reloads itself: mid-reload the elements are not there yet
            await b.wait("document.getElementById('s-overview')?.hidden===false && "
                         "document.getElementById('dataStatus')?.hidden===true", 180)
            assert b.errors == [], b.errors

    asyncio.run(run())


@pytest.fixture
def local_site(tmp_path, monkeypatch):
    """`lenscheck serve` on a working copy with an uncommitted endpoint, and no dashboard data."""
    work = tmp_path / "shop"
    _shop(work)
    _git(work, "init", "-q", "-b", "main")
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "init")
    _write(work, "orders/views.py", "from .models import Order\ndef create(request):\n"
           "    Order.objects.create(email=request.POST['email'])\ndef purge(request):\n    Order.objects.all().delete()\n")
    _write(work, "urls.py", "from django.urls import path\nfrom orders import views\n"
           "urlpatterns = [path('orders/', views.create), path('orders/purge/', views.purge)]\n")
    httpd = _serve_local(tmp_path, str(work))
    yield {"url": f"http://127.0.0.1:{httpd.server_address[1]}", "repo": str(work), "httpd": httpd}
    httpd.shutdown()


def _serve_local(tmp_path, repo, **extra):
    """`lenscheck serve` as main() builds it: the dashboard with a local job runner."""
    (tmp_path / "dash").mkdir()
    cfg = {"repo": repo, "invariants": "", "token": "", "allowed": [], "base_path": "", "preload": {}, "demos": {},
           "demo_dir": "", "dashboard_dir": str(tmp_path / "dash"), "app": "full", "local_owner": True, "policy": None,
           "policy_default": False, "policy_http": None, "policy_ttl": 60, "pii_groups": [], "admin_groups": [],
           "trust_proxy": False, **extra}
    ctx = {"local": True, "clone_dir": None, "allowed_orgs": [], "timeout": 300, "policy": None, "out": str(tmp_path)}
    cfg["jobs"] = jobs_mod.Jobs(jobs_mod.Store(str(tmp_path / "results")), ctx)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.make_handler(cfg))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def test_local_repo_picker(tmp_path, monkeypatch, chrome):
    repo = tmp_path / "shop service"
    _shop(repo)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    choices = iter(["", str(tmp_path), str(repo)])
    monkeypatch.setattr(serve.picker, "command", lambda: ["dialog"])
    monkeypatch.setattr(serve.picker, "choose", lambda cmd: next(choices))
    httpd = _serve_local(tmp_path, "")

    async def run():
        async with websockets.connect(chrome, max_size=None) as ws:
            b = Browser(ws)
            await b.call("Runtime.enable")
            await b.go(f"http://127.0.0.1:{httpd.server_address[1]}/dashboard?app#impact")
            await b.wait("document.querySelector('#impactRoot .repo-field button')", 15)
            await b.js("document.querySelector('#impactRoot .repo-field button').click()")
            browse = "document.querySelector('#repoPicker .pri')"
            await b.wait(browse + " && !" + browse + ".hidden", 10)
            await b.js(browse + ".click()")
            await b.wait("!" + browse + ".disabled", 10)
            assert await b.js("document.querySelector('#impactRoot input').value") == ""
            await b.js(browse + ".click()")
            await b.wait("document.querySelector('#repoPicker').innerText.includes('root folder')", 10)
            await b.js(browse + ".click()")
            await b.wait("document.querySelector('#impactRoot select[aria-label=Base]')?.value==='main'", 10)
            assert await b.js("document.querySelector('#impactRoot input').value") == str(repo)
            assert not await b.js("!!document.querySelector('#repoPicker[open]')")
            # Select the same repo by name in another tool. The audit should start without a second Add click.
            await b.js("location.hash='audit'")
            await b.wait("document.querySelector('#auditRoot .repo-field button')", 15)
            await b.js("document.querySelector('#auditRoot .repo-field button').click()")
            await b.wait("document.querySelector('#repoPicker .repo-choice')", 10)
            await b.js("document.querySelector('#repoPicker .repo-choice').click()")
            await b.wait("document.querySelector('#auditRoot .au-row .repo')", 15)
            assert await b.js("document.querySelector('#auditRoot .au-row .repo').innerText") == str(repo)
            assert b.errors == [], b.errors

    try:
        asyncio.run(run())
    finally:
        httpd.shutdown()


def test_hosted_repo_picker(site, chrome):
    async def run():
        async with websockets.connect(chrome, max_size=None) as ws:
            b = Browser(ws)
            await b.call("Runtime.enable")
            await b.go(site["url"] + "/dashboard#impact")
            await b.wait("document.querySelector('#impactRoot .repo-field button')", 15)
            await b.js("document.querySelector('#impactRoot .repo-field button').click()")
            await b.wait("document.querySelectorAll('#repoPicker .repo-choice').length===2", 10)
            assert await b.js("document.querySelector('#repoPicker .pri').hidden")
            await b.js("const search=document.querySelector('#repoPicker input'); search.value='SHOP';"
                       "search.dispatchEvent(new Event('input'))")
            assert await b.js("document.querySelectorAll('#repoPicker .repo-choice').length") == 1
            await b.js("search.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter'}))")
            await b.wait("document.querySelector('#impactRoot input').value==='acme/shop'", 10)
            await b.wait("document.querySelector('#impactRoot select[aria-label=Base]').value==='main'", 10)
            await b.js("const repo=document.querySelector('#impactRoot input'); repo.value='acme/billing';"
                       "repo.dispatchEvent(new Event('change'))")
            await b.wait("document.querySelector('#impactRoot input').value==='acme/billing'", 10)
            assert b.errors == [], b.errors

    asyncio.run(run())


def test_local_serve_opens_the_same_dashboard_on_this_machines_repo(local_site, chrome):
    async def run():
        async with websockets.connect(chrome, max_size=None) as ws:
            b = Browser(ws)
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            await b.go(local_site["url"] + "/dashboard")
            # no dashboard data: the tools, landing on Review changes for this repo
            await b.wait("!document.getElementById('s-impact').hidden", 20)
            await b.wait("document.querySelector('#impactRoot input')", 20)
            assert await b.js("document.querySelector('#impactRoot input').value") == local_site["repo"]
            shown = await b.js("[...document.querySelectorAll('.side .nav-item')].filter(n=>!n.hidden).map(n=>n.dataset.s)")
            assert {"impact", "audit", "map", "crossrepo", "flow", "inv"} <= set(shown) and "overview" not in shown
            # no refresh job here: the page says how to build the data instead of showing empty views
            await b.wait("document.getElementById('dataStatus').innerText.includes('No dashboard data yet')", 20)
            assert "lenscheck dashboard refresh" in await b.js("document.getElementById('dataStatus').innerText")
            # the repo map of the working tree, with the endpoint not committed yet
            await b.js("location.hash='map'")
            await b.wait("[...document.querySelectorAll('#mapRoot details.mv-ep summary code')].some(c=>c.innerText==='orders/purge/')", 180)
            await b.js("location.hash='flow'")
            await b.wait("(document.querySelector('#flowRoot [role=status]')||{innerText:''}).innerText.includes('entrypoint')", 20)
            # local only: Claude can explain a trace; the picker suggests this repo's entrypoints (no catalog here)
            assert await b.js("!!document.querySelector('#flowRoot .ip-others input[type=checkbox]')")
            assert not await b.js("!!document.querySelector('#flowRoot a[href=\"#flow\"]')")
            await b.wait("document.querySelectorAll('#flowEntries option').length > 0", 30)
            await b.js("const i=document.querySelector('#flowRoot input[aria-label=Entrypoint]');i.value='purge';"
                       "i.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter'}))")
            await b.wait("document.querySelector('#flowRoot [data-f=title]')", 180)          # the uncommitted endpoint
            await b.js("location.hash='inv'")
            await b.wait("document.querySelector('#invRoot [role=status]')", 20)
            assert b.errors == [], b.errors

    asyncio.run(run())


def test_app_scroll_and_pointer_tooltips(site, chrome):
    async def run():
        async with websockets.connect(chrome, max_size=None) as ws:
            b = Browser(ws)
            await b.call("Runtime.enable")
            await b.call("Emulation.setDeviceMetricsOverride", width=1280, height=510, mobile=False, deviceScaleFactor=1)
            await b.go(site["url"] + "/dashboard?app")
            await b.wait("document.querySelector('#scoreboard .scope-link')", 15)
            frame = """['nav.top','#sections'].map(s=>document.querySelector(s).getBoundingClientRect().top)"""
            initial = await b.js(frame)
            # one snapshot draws no trend line, so the shared-tables matrix carries the pointer check
            for view, selector in [("shared", ".mx td[tabindex]")]:
                if view == "shared":
                    await b.js("document.querySelector('[data-s=shared]').click()")
                    await b.wait("!document.querySelector('#s-shared').hidden && !document.querySelector('main').scrollTop", 10)
                    # Keep the real matrix and its event handlers, even with a very small fixture.
                    await b.js("document.querySelector('#s-shared').style.paddingTop='500px'")
                await b.wait(f"document.querySelector('{selector}')", 10)
                await b.js(f"document.querySelector('{selector}').scrollIntoView({{block:'center'}})")
                await b.wait("document.querySelector('main').scrollTop>0", 5)
                await b.js("new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done(true))))")
                assert await b.js(frame) == initial and await b.js("scrollY") == 0
                x, y = await b.js(f"""(()=>{{const r=document.querySelector('{selector}').getBoundingClientRect();
                     return [Math.floor(r.left+r.width/2),Math.floor(r.top+r.height/2)]}})()""")
                assert await b.js(f"document.elementFromPoint({x},{y})?.matches('{selector}')"), (view, x, y)
                await b.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
                await b.wait("document.getElementById('tip').style.opacity==='1'", 5)
                assert await b.js(f"""(()=>{{const r=document.querySelector('#tip').getBoundingClientRect();
                    return Math.min(Math.abs(r.left-{x}),Math.abs(r.right-{x}))<18 &&
                           Math.min(Math.abs(r.top-{y}),Math.abs(r.bottom-{y}))<18}})()""")
            assert b.errors == [], b.errors

    asyncio.run(run())


def test_the_app_window_has_app_chrome_and_the_browser_tab_keeps_its_keys(local_site, chrome, monkeypatch):
    opened = []
    monkeypatch.setattr(serve.webbrowser, "open", lambda url, new: opened.append(url) or True)
    shown = "getComputedStyle(document.querySelector('%s')).display!=='none'"
    key = "document.dispatchEvent(new KeyboardEvent('keydown',{key:'%s',ctrlKey:true,bubbles:true}))"

    async def run():
        async with websockets.connect(chrome, max_size=None) as ws:
            b = Browser(ws)
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            # a browser tab: Help instead of About, search, and only Ctrl+K and ? taken from the browser
            await b.go(local_site["url"] + "/dashboard")
            await b.wait("!document.getElementById('s-impact').hidden", 20)
            assert await b.js(shown % "#hostHelp") and not await b.js(shown % "#aboutBtn")
            assert not await b.js("!!document.querySelector('meta[name=theme-color]')")   # the browser's own colours
            assert await b.js(shown % "#commands")
            assert await b.js("document.dispatchEvent(new KeyboardEvent('keydown',{key:'2',ctrlKey:true,bubbles:true,cancelable:true}))")
            await b.js(key % "k")
            await b.wait("document.getElementById('palette').open", 5)
            await b.js("document.getElementById('palette').close()")
            question = "new KeyboardEvent('keydown',{key:'?',shiftKey:true,bubbles:true})"
            await b.js(f"document.dispatchEvent({question})")
            assert await b.js("document.getElementById('shortcuts').open")
            await b.js("document.getElementById('shortcuts').close()")
            assert await b.js("getComputedStyle(document.querySelector('main')).overflowY==='visible'")
            # Observe the default action after the dashboard's handlers, then cancel the real navigation.
            assert await b.js("""new Promise(done=>{
                window.addEventListener('click',e=>{done(!e.defaultPrevented);e.preventDefault()},{once:true});
                document.querySelector('#hostHelpMenu a[href^=http]').click();
            })""")

            # the app window: About instead of the footer, a title per view, the palette and Ctrl+1…9
            await b.go(local_site["url"] + "/dashboard?app")
            await b.wait("!document.getElementById('s-impact').hidden", 20)
            assert not await b.js(shown % "#hostHelpWrap") and await b.js(shown % "#aboutBtn")
            assert await b.js("document.title") == "Lenscheck — Review changes"
            # the title bar takes the top bar's colour, in either theme
            frame = "document.querySelector('meta[name=theme-color]').content===getComputedStyle(document.querySelector('nav.top')).backgroundColor"
            assert await b.js(frame)
            await b.js("document.querySelector('#aboutBtn').click(); document.querySelector('#about a').click()")
            for _ in range(40):
                if opened:
                    break
                await asyncio.sleep(0.05)
            assert opened == ["https://lenscheck.dev/"]
            assert not await b.js("document.querySelector('#linkError').open")
            await b.js("document.querySelector('#about').close()")
            await b.wait("document.querySelector('#impactRoot input')", 5)
            await b.js(f"document.querySelector('#impactRoot input').dispatchEvent({question})")
            assert not await b.js("document.querySelector('#shortcuts').open")
            await b.js(f"document.dispatchEvent({question})")
            assert await b.js("document.querySelector('#shortcuts').open")
            keys = await b.js("document.querySelector('#keyList').innerText")
            assert all(k in keys for k in ["Ctrl+K", "Ctrl+R", "Ctrl+1", "Review changes", "?", "Findings"])
            assert await b.js("""[...document.querySelectorAll('.nav-item[data-s]:not([hidden])')].slice(0,9)
                .every((button,i)=>[...document.querySelectorAll('#keyList div')].some(row=>
                    row.querySelector('dt').textContent===button.querySelector('.lbl').textContent &&
                    row.querySelector('kbd').textContent==='Ctrl+'+(i+1)))""")
            await b.js("document.querySelector('#shortcuts').close();document.querySelector('#commands').click()")
            await b.js("[...document.querySelectorAll('#palList li')].find(x=>x.innerText.includes('Keyboard shortcuts')).click()")
            assert await b.js("document.querySelector('#shortcuts').open && !document.querySelector('#palette').open")
            await b.js("document.querySelector('#shortcuts').close()")
            await b.js("document.getElementById('themeBtn').click()")
            assert await b.js(frame)
            await b.js(key % "k")
            await b.wait("document.getElementById('palette').open", 5)
            assert await b.js("""[...document.querySelectorAll('#palList [role=option]')]
                .every(item=>item.querySelector('.ico')?.getBBox().width>0)""")
            await b.js("const q=document.getElementById('palQ');q.value='findings';q.dispatchEvent(new Event('input'))")
            assert await b.js("document.querySelector('#palList li').innerText.startsWith('Findings')")
            await b.js("document.getElementById('palQ').dispatchEvent(new KeyboardEvent('keydown',{key:'Enter'}))")
            await b.wait("!document.getElementById('s-audit').hidden && !document.getElementById('palette').open", 10)
            await b.js(key % "1")
            await b.wait("!document.getElementById('s-impact').hidden", 10)
            assert b.errors == [], b.errors

            # the server goes away: one clear state instead of broken views
            local_site["httpd"].shutdown()
            local_site["httpd"].server_close()
            await b.wait("document.getElementById('stopped').open", 20)

    asyncio.run(run())


DEMO = {"title": "Add a purge endpoint", "base": "1111111", "head": "2222222", "shortstat": "1 file changed",
        "verdict": {"sev": "🔴", "headline": "🔴 Anyone can delete every order", "counts": {"🔴": 1}},
        "changes": [{"sev": "🔴", "kind": "NEW ENDPOINT", "route": "orders/purge/", "why": "open, deletes orders",
                     "auth": "open", "tables": ["orders"], "unknowns": ["pii ?: reads Order"],
                     "investigate": [{"where": "orders/views.py:4", "fact": "handler purge (GET)"}],
                     "graph": {"nodes": [{"id": "r", "label": "orders/purge/", "type": "route", "state": "added"},
                                         {"id": "h", "label": "purge", "type": "handler", "loc": "orders/views.py:4",
                                          "state": "added"}],
                               "edges": [{"from": "r", "to": "h", "kind": "handled by", "state": "added"}]}}],
        "raw_diff": "diff --git a/orders/views.py b/orders/views.py\n--- a/orders/views.py\n+++ b/orders/views.py\n"
                    "@@ -3,0 +4,2 @@\n+def purge(request):\n+    Order.objects.all().delete()\n"}


@pytest.fixture
def demo_site(tmp_path):
    """A public demo server (no login, reachable from the network): one pre-baked review, nothing else to read."""
    d = tmp_path / "demos"
    d.mkdir()
    (d / "manifest.json").write_text(json.dumps([{"id": "purge", "title": "An open purge", "file": "purge.json"}]))
    (d / "purge.json").write_text(json.dumps(DEMO))
    httpd = _serve_local(tmp_path, str(tmp_path), demos=serve._load_demos(str(d)), demo_dir=str(d), demo_only=True)
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def test_a_public_demo_server_opens_on_its_example_in_the_same_report(demo_site, chrome):
    async def run():
        async with websockets.connect(chrome, max_size=None) as ws:
            b = Browser(ws)
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            await b.go(demo_site + "/dashboard")
            await b.wait("document.querySelector('#impactRoot .verdict .big')", 20)
            shown = await b.js("[...document.querySelectorAll('.side .nav-item[data-s]')].filter(n=>!n.hidden).map(n=>n.dataset.s)")
            assert shown == ["impact"] and "demo=purge" in await b.js("location.hash"), shown
            await b.js("document.querySelector('#impactRoot tr.ip-row .xbtn').click()")
            await b.wait("document.querySelector('#impactRoot .ip-detail svg.lc-graph')", 10)
            await b.js("document.querySelector('#impactRoot .ip-detail svg g[data-loc]')"
                       ".dispatchEvent(new MouseEvent('click',{bubbles:true}))")
            await b.wait("(document.querySelector('#impactRoot .mv-snhead')||{innerText:''}).innerText.includes('no source')", 10)
            await b.js("[...document.querySelectorAll('#impactRoot .ip-detail .seg button')].find(t=>t.innerText==='Where to look').click()")
            where = await b.js("document.querySelector('#impactRoot .ip-detail').innerText")
            assert "unresolved: pii ?: reads Order" in where and "[object" not in where, where
            assert b.errors == [], b.errors

    asyncio.run(run())


def test_desktop_restores_open_repositories_and_finds_real_issues(tmp_path, monkeypatch, chrome):
    from lenscheck.server import agents
    prompts = []
    def answer(exe, prompt, cancel, agent, model):
        prompts.append((agent, model, prompt))
        return {"notes": [{"text": "Verify the controller.", "refs": ["F1"]}]}
    monkeypatch.setattr(agents, "executable", lambda agent: "simulated")
    monkeypatch.setattr(agents, "run", answer)
    repos = [tmp_path / folder / "shop" for folder in ("backend", "orders")]
    for repo in repos:
        _shop(repo)
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "init")
    choices = iter(map(str, repos))
    monkeypatch.setattr(serve.picker, "command", lambda: ["dialog"])
    monkeypatch.setattr(serve.picker, "choose", lambda cmd: next(choices))
    httpd = _serve_local(tmp_path, "", desktop=True)
    (tmp_path / "dash" / "dashboard.json").write_text('{"name": "Team data"}')
    url = f"http://127.0.0.1:{httpd.server_port}/dashboard?app"

    async def run():
        async with websockets.connect(chrome, max_size=None) as ws:
            b = Browser(ws)
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            await b.go(url + "#settings")
            await b.wait("document.querySelector('.ws-empty .pri')", 10)
            assert not await b.js("!!document.querySelector('[data-s=settings], #s-settings, [data-s=alerts], #setupBtn')")
            await b.js("document.querySelector('.ws-empty .pri').click()")
            await b.wait("document.querySelectorAll('.ws-repos tbody tr').length===1", 10)
            await b.js("document.querySelector('#addRepo').click();document.querySelector('dialog[open] .pri').click()")
            await b.wait("document.querySelectorAll('.ws-repos tbody tr').length===2", 10)
            await b.go(url)
            await b.wait("document.querySelectorAll('.ws-repos tbody tr').length===2", 10)
            assert await b.js("document.querySelector('#scopeSel').innerText.includes('orders/shop')")
            assert await b.js("document.querySelectorAll('main .ws-repos .st.none').length===2")
            assert not await b.js(r"performance.getEntriesByType('resource').some(e=>/api\/(policy|dashboard|audit|jobs)/.test(e.name))")
            await b.js("document.querySelector('#s-overview .head .pri').click()")
            assert await b.js("document.querySelector('dialog[open]').innerText.includes('orders/shop')")
            await b.js("document.querySelector('dialog[open] .pri').click()")
            await b.wait("document.querySelectorAll('.ws-repos .st.ok').length===2", 30)
            metric = "document.querySelector('[data-metric=critical]')"
            count = await b.js("Number(" + metric + ".querySelector('.val').textContent)")
            assert count > 0
            await b.js(metric + ".click()")
            await b.wait("document.querySelector('#auditRoot .ws-item')", 10)
            assert await b.js("document.querySelectorAll('#auditRoot .ws-item').length") == count
            # Back returns to the same filtered entry. A new metric click always shows its count.
            for symbol in ("high", "critical"):
                await b.js("document.querySelector('[data-s=overview]').click()")
                selector = f"document.querySelector('[data-metric={symbol}]')"
                await b.wait("!document.querySelector('#s-overview').hidden", 5)
                await b.js(selector + ".click()")
                await b.wait("!document.querySelector('#s-audit').hidden", 5)
                await b.js("""{const term=document.querySelector('#auditRoot input[type=search]');
                    term.value='absent';term.dispatchEvent(new Event('input',{bubbles:true}));
                    document.querySelector('[data-s=overview]').click()}""")
                await b.wait("!document.querySelector('#s-overview').hidden", 5)
                await b.js("history.back()")
                await b.wait("!document.querySelector('#s-audit').hidden", 5)
                assert await b.js("document.querySelector('#auditRoot input[type=search]').value") == "absent"
                await b.js("history.forward()")
                await b.wait("!document.querySelector('#s-overview').hidden", 5)
                expected = await b.js("Number(" + selector + ".querySelector('.val').textContent)")
                await b.js(selector + ".click()")
                await b.wait("!document.querySelector('#s-audit').hidden", 5)
                assert await b.js("document.querySelector('#auditRoot input[type=search]').value") == ""
                assert await b.js("document.querySelectorAll('#auditRoot .ws-item').length") == expected
            assert not await b.js("!!document.querySelector('#auditRoot [data-assist]')")
            await b.js("document.querySelector('#preferences').click();document.querySelector('#aiAssistant').click()")
            await b.wait("document.querySelector('.ai-settings select')", 10)
            await b.js("const pref=document.querySelector('.ai-settings select');pref.value='codex';pref.onchange();"
                       "const model=document.querySelector('.ai-settings input');model.value='demo';model.oninput();"
                       "document.querySelector('dialog[open]').close()")
            await b.js("document.querySelector('#auditRoot [data-assist]').click()")
            ready = "document.querySelector('#assistPanel .pri:not([disabled])')"
            await b.wait(ready, 10)
            assert await b.js("document.querySelector('#assistPanel select').value==='codex' && "
                              "document.querySelector('#assistPanel input[aria-label=Model]').value==='demo'")
            prompt = await b.js("document.querySelector('#assistPanel pre').textContent")
            assert not prompts and "orders/" not in prompt and '"source"' not in prompt
            await b.js("const one=document.querySelector('#assistPanel select');one.value='gemini';one.onchange();"
                       "document.querySelector('#assistPanel input[type=checkbox]').click()")
            assert await b.js("document.querySelector('#assistPanel .pri').disabled")
            await b.wait(ready, 10)
            prompt = await b.js("document.querySelector('#assistPanel pre').textContent")
            assert not prompts and '"source"' in prompt
            await b.js("document.querySelector('#assistPanel .pri').click()")
            await b.wait("document.querySelector('#assistPanel').innerText.includes('Verify the controller.')", 10)
            assert prompts == [("gemini", "", prompt)]
            await b.js("[...document.querySelectorAll('#assistPanel button')].find(b=>b.textContent==='Ask a follow-up').click()")
            await b.wait(ready, 8)
            assert "Verify the controller." not in await b.js("document.querySelector('#assistPanel pre').textContent")
            await b.js("document.querySelector('#assistPanel .ai-controls > label:last-child input[type=checkbox]').click()")
            await b.wait(ready, 8)
            assert "Verify the controller." in await b.js("document.querySelector('#assistPanel pre').textContent")
            assert len(prompts) == 1
            await b.js("document.querySelector('#assistPanel').close()")
            await b.wait("!document.querySelector('#assistPanel')", 5)
            await b.js("document.querySelector('#auditRoot [data-assist]').click()")
            await b.wait(ready, 10)
            assert await b.js("document.querySelector('#assistPanel select').value==='codex' && "
                              "!document.querySelector('#assistPanel input[type=checkbox]').checked")
            await b.js("document.querySelector('#assistPanel').close()")
            await b.js("document.querySelector('#auditRoot .ws-actions button').click()")
            await b.wait("document.querySelector('#auditRoot a[href^=\"#tracked\"]')", 10)
            await b.js("document.querySelector('[data-s=overview]').click()")
            await b.wait("!document.querySelector('#s-overview').hidden", 10)
            assert await b.js("document.querySelector('[data-metric=track] .val').textContent") == "1"
            await b.js("document.querySelector('.ws-repos .scope-link').click()")
            await b.wait("document.querySelectorAll('.ws-repos tbody tr').length===1", 10)
            assert await b.js("Number(" + metric + ".querySelector('.val').textContent)") == count // 2
            await b.js("document.querySelector('[data-s=map]').click()")
            await b.wait("document.querySelector('#mapRoot details.mv-ep')", 30)
            await b.js("document.querySelector('#mapRoot details.mv-ep').open=true")
            await b.wait("document.querySelector('#mapRoot [data-pin]')", 5)
            await b.js("document.querySelector('#mapRoot [data-pin]').click()")
            await b.wait("document.querySelector('#mapRoot [data-pin]').textContent==='View saved API'", 8)
            await b.js("document.querySelector('#mapRoot [data-pin]').click()")
            await b.wait("document.querySelector('#mapRoot .mv-graph svg') && location.hash.includes('saved=1')", 8)
            await b.wait("document.querySelector('#mapRoot').innerText.includes('Remove bookmark')", 5)
            bookmarked = await b.js("location.href")
            await b.go("about:blank")
            await b.go(bookmarked)
            await b.wait("document.querySelector('#mapRoot .mv-graph svg')", 10)
            resources = await b.js("performance.getEntriesByType('resource').map(e=>e.name.split('?')[0].split('/').pop())")
            assert "bookmarks" in resources and not {"map", "jobs", "source", "refs"}.intersection(resources), resources
            assert await b.js("document.querySelector('#mapRoot').innerText.includes('Remove bookmark')")
            await b.js("document.querySelector('[data-s=impact]').click()")
            await b.wait("document.querySelector('#impactRoot select[aria-label=Base]')?.value==='main'", 10)
            assert await b.js("document.querySelector('#impactRoot input').value") == str(repos[0])
            await b.js("const sel=document.querySelector('#scopeSel');sel.selectedIndex=2;sel.dispatchEvent(new Event('change'))")
            await b.wait("document.querySelector('#impactRoot input').value.includes('/orders/shop')", 10)
            await b.js("location.hash='flow?explain=1'")
            await b.wait("document.querySelector('#flowRoot input[aria-label=Entrypoint]')", 10)
            assert not await b.js("document.querySelector('#flowRoot').innerText.includes('Claude')")
            assert not b.errors, b.errors

    try:
        asyncio.run(run())
    finally:
        httpd.shutdown()


def test_desktop_watches_a_saved_api_and_reviews_a_new_write(tmp_path, monkeypatch, chrome):
    repo = tmp_path / "code" / "shop"
    _shop(repo)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    monkeypatch.setattr(serve.picker, "command", lambda: ["dialog"])
    monkeypatch.setattr(serve.picker, "choose", lambda cmd: str(repo))
    httpd = _serve_local(tmp_path, "", desktop=True)
    url = f"http://127.0.0.1:{httpd.server_port}/dashboard?app"
    pin = "document.querySelector('#mapRoot details.mv-ep[open] [data-pin]')"

    async def run():
        async with websockets.connect(chrome, max_size=None) as ws:
            b = Browser(ws)
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            await b.go(url)
            await b.wait("document.querySelector('.ws-empty .pri')", 10)
            await b.js("document.querySelector('.ws-empty .pri').click()")
            await b.wait("document.querySelectorAll('.ws-repos tbody tr').length===1", 10)
            await b.js("document.querySelector('[data-s=map]').click()")
            await b.wait("[...document.querySelectorAll('#mapRoot details.mv-ep')].some(d=>d._route==='orders/')", 30)
            await b.js("[...document.querySelectorAll('#mapRoot details.mv-ep')].find(d=>d._route==='orders/').open=true")
            await b.wait(pin, 5)
            await b.js(pin + ".click()")
            await b.wait(pin + ".textContent==='View saved API'", 8)
            await b.js(pin + ".click()")
            await b.wait("document.querySelector('#mapRoot [data-watch]')", 8)
            assert await b.js("document.querySelector('#mapRoot [data-state]').dataset.state") == "no_change"
            await b.js("document.querySelector('#mapRoot [data-watch]').click()")
            await b.wait("document.querySelector('#mapRoot [data-watch]').getAttribute('aria-pressed')==='true'", 8)
            _write(repo, "orders/models.py", "from django.db import models\nclass Order(models.Model):\n"
                   "    email = models.EmailField()\n    class Meta:\n        db_table = 'orders'\n"
                   "class Refund(models.Model):\n    class Meta:\n        db_table = 'refunds'\n")
            _write(repo, "orders/views.py", "from django.contrib.auth.decorators import login_not_required\n"
                   "from .models import Order, Refund\n@login_not_required\ndef create(request):\n"
                   "    Order.objects.create(email=request.POST['email'])\n    Refund.objects.create()\n")
            await b.go(url + "#overview")
            await b.wait("document.querySelector('#s-overview .head .pri:not([disabled])')", 10)
            assert await b.js("document.querySelector('[data-watched] [data-count]').textContent") == "0"
            await b.wait("document.querySelector('[data-watched]').innerText.includes('need a map')", 5)
            assert not await b.js("document.querySelector('[data-watched]').innerText.includes('No changes')")
            await b.js("document.querySelector('#s-overview .head .pri').click()")
            for _ in range(240):
                count = await b.js("fetch('api/workspace',{cache:'no-store'}).then(r=>r.json()).then(d=>d.watched.count)")
                if count == 1:
                    break
                await asyncio.sleep(0.25)
            assert count == 1
            await b.go("about:blank")
            await b.go(url + "#overview")
            await b.wait("document.querySelector('[data-watched] [data-count]')?.textContent==='1'", 10)
            assert await b.js("document.querySelector('[data-watched]').innerText.includes('orders/')")
            await b.js("document.querySelector('[data-watched] a.ws-item').click()")
            await b.wait("document.querySelector('#mapRoot .mv-compare svg')", 10)
            changes = await b.js("document.querySelector('#mapRoot .mv-changes').innerText")
            assert "+ added" in changes and "write Refund" in changes and "removed" not in changes, changes
            assert await b.js("document.querySelector('#mapRoot .mv-compare svg').innerHTML.includes('refunds')")
            saved = await b.js("location.href")
            await b.js("document.querySelector('#mapRoot [data-review]').click()")
            await b.wait("document.querySelector('#mapRoot [data-state]')?.dataset.state==='no_change'", 10)
            await b.go("about:blank")
            await b.go(saved)
            await b.wait("document.querySelector('#mapRoot .mv-compare svg')", 10)
            resources = await b.js("performance.getEntriesByType('resource').map(e=>e.name.split('?')[0].split('/').pop())")
            assert "bookmarks" in resources and not {"map", "jobs", "source", "refs"}.intersection(resources), resources
            assert await b.js("document.querySelector('#mapRoot .mv-compare').innerText.includes('No observed behavior change')")
            await b.go(url + "#overview")
            await b.wait("document.querySelector('[data-watched] [data-count]')?.textContent==='0'", 10)
            assert await b.js("document.querySelector('[data-watched]').innerText.includes('No changes in watched APIs')")
            assert not b.errors, b.errors

    try:
        asyncio.run(run())
    finally:
        httpd.shutdown()


def test_desktop_relinks_a_moved_route_and_asks_after_a_branch_switch(tmp_path, monkeypatch, chrome):
    repo = tmp_path / "code" / "shop"
    _shop(repo)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    monkeypatch.setattr(serve.picker, "command", lambda: ["dialog"])
    monkeypatch.setattr(serve.picker, "choose", lambda cmd: str(repo))
    monkeypatch.setattr(jobs_mod, "FORCE_EVERY", 0)
    httpd = _serve_local(tmp_path, "", desktop=True)
    url = f"http://127.0.0.1:{httpd.server_port}/dashboard?app"
    pin = "document.querySelector('#mapRoot details.mv-ep[open] [data-pin]')"
    remap = ("(async()=>{const h={'Content-Type':'application/json','X-Lenscheck':'1'};"
             "const r=await (await fetch('api/jobs',{method:'POST',headers:h,body:JSON.stringify({kind:'map',repo:"
             + json.dumps(str(repo)) + ",branch:''})})).json();const id=r.jobs[0].job.id;"
             "for(let i=0;i<240;i++){const j=await (await fetch('api/jobs/'+id)).json();"
             "if(j.state==='done'||j.state==='failed')return j.state;await new Promise(f=>setTimeout(f,250));}"
             "return 'timeout';})()")

    async def run():
        async with websockets.connect(chrome, max_size=None) as ws:
            b = Browser(ws)
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            await b.go(url)
            await b.wait("document.querySelector('.ws-empty .pri')", 10)
            await b.js("document.querySelector('.ws-empty .pri').click()")
            await b.wait("document.querySelectorAll('.ws-repos tbody tr').length===1", 10)
            await b.js("document.querySelector('[data-s=map]').click()")
            await b.wait("[...document.querySelectorAll('#mapRoot details.mv-ep')].some(d=>d._route==='orders/')", 30)
            await b.js("[...document.querySelectorAll('#mapRoot details.mv-ep')].find(d=>d._route==='orders/').open=true")
            await b.wait(pin, 5)
            await b.js(pin + ".click()")
            await b.wait(pin + ".textContent==='View saved API'", 8)
            await b.js(pin + ".click()")
            await b.wait("document.querySelector('#mapRoot [data-state]')", 8)
            saved = await b.js("location.href")
            _write(repo, "urls.py", "from django.urls import path\nfrom orders import views\n"
                   "urlpatterns = [path('orders/new/', views.create)]\n")
            assert await b.js(remap) == "done"
            await b.go("about:blank")
            await b.go(saved)
            await b.wait("document.querySelector('#mapRoot [data-relink]')", 10)
            assert await b.js("document.querySelector('#mapRoot [data-state]').dataset.state") == "not_observed"
            assert await b.js("document.querySelector('#mapRoot .callout').innerText.includes('orders/new/')")
            await b.js("window.confirm=()=>true;document.querySelector('#mapRoot [data-relink]').click()")
            await b.wait("document.querySelector('#mapRoot [data-state]')?.dataset.state==='changed'", 10)
            assert await b.js("document.querySelector('#mapRoot summary').innerText.includes('now at orders/new/')")
            await b.js("document.querySelector('#mapRoot [data-compare]').click()")
            await b.wait("document.querySelector('#mapRoot .mv-compare svg')", 10)
            full = await b.js("document.querySelectorAll('#mapRoot .mv-compare svg g[data-g]').length")
            await b.js("const c=document.querySelector('#mapRoot [data-changes-only]');c.click()")
            await b.wait("document.querySelectorAll('#mapRoot .mv-compare svg g[data-g]').length<" + str(full), 5)
            assert await b.js("document.querySelector('#mapRoot [data-changes-only]').checked")
            await b.js("document.querySelector('#mapRoot [data-review]').click()")
            await b.wait("document.querySelector('#mapRoot [data-state]')?.dataset.state==='no_change'", 10)
            _git(repo, "checkout", "-q", "-b", "feature")
            _write(repo, "settings.py", "INSTALLED_APPS = ['orders', 'reports']\nDEBUG = False\n")
            assert await b.js(remap) == "done"
            await b.go("about:blank")
            await b.go(saved)
            await b.wait("document.querySelector('#mapRoot [data-rebase]')", 10)
            assert await b.js("document.querySelector('#mapRoot [data-state]').dataset.state") == "branch_switched"
            assert await b.js("document.querySelector('#mapRoot .callout').innerText.includes('feature')")
            await b.js("document.querySelector('#mapRoot [data-rebase]').click()")
            await b.wait("document.querySelector('#mapRoot [data-state]')?.dataset.state==='no_change' && "
                         "!document.querySelector('#mapRoot [data-rebase]')", 10)
            assert not b.errors, b.errors

    try:
        asyncio.run(run())
    finally:
        httpd.shutdown()


def test_desktop_compares_side_by_side_highlights_a_change_and_cleans_up(tmp_path, monkeypatch, chrome):
    repo = tmp_path / "code" / "shop"
    _shop(repo)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    monkeypatch.setattr(serve.picker, "command", lambda: ["dialog"])
    monkeypatch.setattr(serve.picker, "choose", lambda cmd: str(repo))
    monkeypatch.setattr(jobs_mod, "FORCE_EVERY", 0)
    httpd = _serve_local(tmp_path, "", desktop=True)
    url = f"http://127.0.0.1:{httpd.server_port}/dashboard?app"
    pin = "document.querySelector('#mapRoot details.mv-ep[open] [data-pin]')"
    box = "document.querySelector('#mapRoot .mv-compare')"
    views = ("from .models import Order, Refund\ndef create(request):\n"
             "    Order.objects.create(email=request.POST['email'])\n    Refund.objects.create()\n")

    async def scan(b, versions):
        # a map job straight through the job API (as Scan does), then wait for the saved list to see it
        await b.js("fetch('api/jobs',{method:'POST',headers:{'Content-Type':'application/json','X-Lenscheck':'1'},"
                   f"body:JSON.stringify({{kind:'map',repo:{json.dumps(str(repo))}}})}}).then(r=>r.status)")
        for _ in range(240):
            n = await b.js("fetch('api/bookmarks',{method:'POST',headers:{'Content-Type':'application/json',"
                           f"'X-Lenscheck':'1'}},body:JSON.stringify({{action:'list',repo:{json.dumps(str(repo))}}})}})"
                           ".then(r=>r.json()).then(d=>d.items[0].versions.length)")
            if n == versions:
                return
            await asyncio.sleep(0.25)
        raise AssertionError(f"expected {versions} versions, saw {n}")

    async def run():
        async with websockets.connect(chrome, max_size=None) as ws:
            b = Browser(ws)
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            await b.go(url)
            await b.wait("document.querySelector('.ws-empty .pri')", 10)
            await b.js("document.querySelector('.ws-empty .pri').click()")
            await b.wait("document.querySelectorAll('.ws-repos tbody tr').length===1", 10)
            await b.js("document.querySelector('[data-s=map]').click()")
            await b.wait("[...document.querySelectorAll('#mapRoot details.mv-ep')].some(d=>d._route==='orders/')", 30)
            await b.js("[...document.querySelectorAll('#mapRoot details.mv-ep')].find(d=>d._route==='orders/').open=true")
            await b.wait(pin, 5)
            await b.js(pin + ".click()")
            await b.wait(pin + ".textContent==='View saved API'", 8)
            _write(repo, "orders/models.py", "from django.db import models\nclass Order(models.Model):\n"
                   "    email = models.EmailField()\n    class Meta:\n        db_table = 'orders'\n"
                   "class Refund(models.Model):\n    class Meta:\n        db_table = 'refunds'\n")
            _write(repo, "orders/views.py", views)
            await scan(b, 2)
            _write(repo, "orders/views.py", "\n" + views)        # a line move: one more version, same facts
            await scan(b, 3)
            await b.js(pin + ".click()")
            await b.wait("document.querySelector('#mapRoot [data-compare]')", 8)
            # compare the saved version with the newest: the new write is the change
            await b.js("document.querySelector('#mapRoot [data-compare]').click()")
            await b.wait(box + "?.querySelector('svg')", 10)
            await b.js(box + ".querySelector('[data-side]').click()")
            await b.wait(box + ".querySelectorAll('.mv-side svg').length===2", 5)
            hidden = "el=>getComputedStyle(el).visibility==='hidden'"
            assert await b.js(f"({hidden})({box}.querySelector('.mv-before [data-id=\"table:Refund\"]'))")
            assert not await b.js(f"({hidden})({box}.querySelector('.mv-after [data-id=\"table:Refund\"]'))")
            assert not await b.js(f"({hidden})({box}.querySelector('.mv-before [data-id=\"handler:create\"]'))")
            vb = "[...document.querySelectorAll('#mapRoot .mv-side svg')].map(s=>s.getAttribute('viewBox'))"
            first = await b.js(vb)
            await b.js(box + ".querySelector('[data-zoom=in]').click()")
            zoomed = await b.js(vb)
            assert zoomed[0] == zoomed[1] and zoomed != first, (first, zoomed)
            await b.js("document.querySelector('[data-tab=notes]').click()")
            await b.wait("!document.querySelector('#s-library').hidden && document.querySelector('#s-library input')", 10)
            await b.js("history.back()")
            await b.wait(box + "?.querySelectorAll('.mv-side svg').length===2", 10)
            assert await b.js(vb) == zoomed
            await b.js(box + ".querySelector('[data-zoom=reset]').click()")
            assert await b.js(vb) == first
            change = (f"[...{box}.querySelectorAll('.mv-changes [data-ids]')]"
                      ".find(x=>x.textContent.includes('write Refund'))")
            await b.js(change + ".click()")
            assert await b.js(change + ".getAttribute('aria-pressed')") == "true"
            for pane in (".mv-before", ".mv-after"):
                assert await b.js(f"!!{box}.querySelector('{pane} [data-id=\"handler:create\"].lc-hl')"), pane
            # one column and no sideways scroll in a narrow window
            await b.call("Emulation.setDeviceMetricsOverride", width=600, height=900, deviceScaleFactor=1, mobile=False)
            assert await b.js("document.documentElement.scrollWidth===document.documentElement.clientWidth")
            await b.call("Emulation.clearDeviceMetricsOverride")
            # storage: the preview says what Confirm removes, and nothing goes before Confirm
            await b.wait("document.querySelector('#mapRoot [data-storage]')?.textContent.includes('3 versions')", 8)
            await b.js("document.querySelector('#mapRoot [data-cleanup]').click()")
            await b.wait("document.querySelector('#mapRoot [data-cleanup-confirm]')", 5)
            preview = await b.js("document.querySelector('#mapRoot [data-cleanup-confirm]').closest('.callout').innerText")
            assert "Removes 1 old automatic version" in preview, preview
            listed = ("fetch('api/bookmarks',{method:'POST',headers:{'Content-Type':'application/json','X-Lenscheck':'1'},"
                      f"body:JSON.stringify({{action:'list',repo:{json.dumps(str(repo))}}})}})"
                      ".then(r=>r.json()).then(d=>d.items[0].versions.length)")
            assert await b.js(listed) == 3                      # the preview removed nothing
            await b.js("document.querySelector('#mapRoot [data-cleanup-confirm]').click()")
            await b.wait("document.querySelector('#mapRoot [data-storage]')?.textContent.includes('2 versions')", 8)
            saved = await b.js("location.href")
            await b.go("about:blank")
            await b.go(saved)
            await b.wait("document.querySelector('#mapRoot [data-storage]')", 10)
            resources = await b.js("performance.getEntriesByType('resource').map(e=>e.name.split('?')[0].split('/').pop())")
            assert "bookmarks" in resources and not {"map", "jobs", "source", "refs"}.intersection(resources), resources
            assert not b.errors, b.errors

    try:
        asyncio.run(run())
    finally:
        httpd.shutdown()


def test_desktop_reviews_uncommitted_changes_without_touching_git(tmp_path, monkeypatch, chrome):
    repo = tmp_path / "code" / "shop"
    _shop(repo)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    monkeypatch.setattr(serve.picker, "command", lambda: ["dialog"])
    monkeypatch.setattr(serve.picker, "choose", lambda cmd: str(repo))
    monkeypatch.setattr(jobs_mod, "FORCE_EVERY", 0)
    httpd = _serve_local(tmp_path, "", desktop=True)
    url = f"http://127.0.0.1:{httpd.server_port}/dashboard?app"
    root = "document.querySelector('#impactRoot')"
    views = ("from django.contrib.auth.decorators import login_not_required\nfrom .models import Order, Refund\n"
             "@login_not_required\ndef create(request):\n    Order.objects.create(email=request.POST['email'])\n"
             "    Refund.objects.create()\n")

    def git_state():
        env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
        out = [subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, env=env).stdout
               for a in (["rev-parse", "HEAD"], ["show-ref"], ["stash", "list"], ["status", "--porcelain"])]
        return out + [hashlib.sha256((repo / ".git" / "index").read_bytes()).hexdigest(),
                      (repo / ".git" / "worktrees").exists()]

    _write(repo, "orders/models.py", "from django.db import models\nclass Order(models.Model):\n"
           "    email = models.EmailField()\n    class Meta:\n        db_table = 'orders'\n"
           "class Refund(models.Model):\n    class Meta:\n        db_table = 'refunds'\n")
    _write(repo, "orders/views.py", views)
    subprocess.run(["git", "-C", str(repo), "status"], capture_output=True)      # git settles its own index first
    before = git_state()

    async def run():
        async with websockets.connect(chrome, max_size=None) as ws:
            b = Browser(ws)
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            await b.go(url)
            await b.wait("document.querySelector('.ws-empty .pri')", 10)
            await b.js("document.querySelector('.ws-empty .pri').click()")
            await b.wait("document.querySelectorAll('.ws-repos tbody tr').length===1", 10)
            await b.js("document.querySelector('[data-s=impact]').click()")
            working = f"[...{root}.querySelectorAll('.ip-pick .seg button')].find(x=>x.textContent==='Working tree')"
            await b.wait(working, 10)
            await b.js(working + ".click()")
            await b.wait(f"{root}.querySelector('select[aria-label=Base]')?.value==='HEAD'", 10)
            await b.js(f"{root}.querySelector('[data-g=run-review]').click()")
            await b.wait(f"{root}.querySelector('.verdict .big')", 120)
            assert "working=1" in await b.js("location.hash")
            sub = await b.js(f"{root}.querySelector('.verdict').parentElement.querySelector('.sub').innerText")
            assert sub.startswith("Working tree vs ") and "wt-" not in sub, sub
            assert await b.js(f"[...{root}.querySelectorAll('tr.ip-row')].some(r=>r.innerText.includes('orders/'))")
            await b.js("""window.applyReport = (files, revision) => {
                const field=document.querySelector('#impactRoot [aria-label="Coverage JSON"]'), dt=new DataTransfer();
                const sha=field.closest('details').querySelector('code').textContent;
                dt.items.add(new File([JSON.stringify({meta:{revision:revision||sha},files})],"report.json"));
                field.files=dt.files;field.closest('details').querySelector('button').click()
            };window.measured={'orders/views.py':{executed_lines:[4],missing_lines:[5]}};
            applyReport(measured,'wrong')""")
            badge = "document.querySelector('#impactRoot [data-coverage]')?.textContent"
            await b.wait(badge + "==='Coverage outdated'", 5)
            await b.js("applyReport({})")
            await b.wait(badge + "==='Coverage unknown'", 5)
            await b.js("applyReport(measured)")
            await b.wait(badge + ".includes('Partial')", 5)
            # the change's source comes from the file on disk, not from a commit
            await b.js(f"{root}.querySelector('tr.ip-row .xbtn').click()")
            await b.wait(f"{root}.querySelector('.ip-detail svg.lc-graph')", 10)
            await b.js(f"[...{root}.querySelectorAll('.ip-detail .seg button')].find(t=>t.innerText==='Where to look').click()")
            await b.js(f"{root}.querySelector('.ip-detail .mv-fact.clk').click()")
            await b.wait(f"{root}.querySelector('.ip-detail .mv-snline.hl')", 30)
            assert "Refund.objects.create" in await b.js(f"{root}.querySelector('.ip-detail').innerText")
            saved = await b.js("location.href")
            # an edit after the report: reopening shows it is out of date
            _write(repo, "orders/views.py", views + "    Order.objects.all().delete()\n")
            await b.go("about:blank")
            await b.go(saved)
            await b.wait(f"{root}.querySelector('.verdict .big')", 30)
            await b.wait(f"{root}.innerText.includes('the files changed since this report')", 10)
            assert git_state() == before
            # once everything is committed, the working tree has nothing to review
            _git(repo, "add", "-A")
            _git(repo, "commit", "-qm", "refunds")
            await b.js(f"[...{root}.querySelectorAll('.ip-pick .btn')].find(x=>x.textContent==='Refresh').click()")
            await b.wait(f"{root}.innerText.includes('No changes against')", 60)
            assert not b.errors, b.errors

    try:
        asyncio.run(run())
    finally:
        httpd.shutdown()



def test_desktop_library_search_trace_coverage_and_collections(tmp_path, chrome):
    from test_jobs import _post
    repos = [tmp_path / "store@v2", tmp_path / "backoffice"]
    httpd = _serve_local(tmp_path, "", desktop=True)
    url = f"http://127.0.0.1:{httpd.server_port}/dashboard?app"
    for repo in repos:
        _shop(repo)
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "init")
        assert _post(httpd, "/api/workspace", {"action": "add", "repo": str(repo)})[0] == 200

    async def run():
        async with websockets.connect(chrome, max_size=None) as ws:
            b = Browser(ws)
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            await b.go(url + "#map?repo=" + str(repos[0]) + "&q=orders/")
            await b.wait("document.querySelector('#mapRoot [data-pin]')", 20)
            await b.js("""const file=document.querySelector('[aria-label="Coverage JSON"]'), dt=new DataTransfer();
                dt.items.add(new File([JSON.stringify({files:{"orders/views.py":{executed_lines:[4],missing_lines:[5]}}})],
                    "coverage.json"));file.files=dt.files;
                const rev=document.querySelector('[aria-label="Coverage revision"]');
                rev.value='other';file.closest('details').querySelector('button').click()""")
            await b.wait("document.querySelector('[data-coverage]')?.textContent==='Coverage outdated'", 5)
            await b.js("""const nextFile=document.querySelector('[aria-label="Coverage JSON"]');
                nextFile.files=dt.files;
                document.querySelector('[aria-label="Coverage revision"]').value=nextFile.closest('details').querySelector('code').textContent;
                nextFile.closest('details').querySelector('button').click()""")
            await b.wait("document.querySelector('[data-coverage]')?.textContent.includes('measured')", 5)
            await b.js("document.querySelector('#mapRoot .mv-ep').open=true")
            await b.wait("document.querySelector('#mapRoot [data-pin]')", 5)
            await b.js("document.querySelector('#mapRoot [data-pin]').nextElementSibling.click()")
            await b.js("document.querySelector('dialog[open] textarea').value='Order note';document.querySelector('dialog[open] .pri').click()")
            await b.wait("!document.querySelector('dialog[open]')", 5)
            await b.js("{document.querySelector('#commands').click();const q=document.querySelector('#palQ');"
                       "q.value='order';q.dispatchEvent(new Event('input'))}")
            await b.js("[...document.querySelectorAll('#palList li')].pop().click()")    # the palette's last row searches everything
            await b.wait("document.querySelector('#s-search').innerText.includes('Order note')", 10)
            assert await b.js("document.querySelector('#s-search').innerText.includes('orders/')")
            await b.js("""performance.clearResourceTimings();
                const term=document.querySelector('#s-search input');term.value='create';
                term.dispatchEvent(new Event('input',{bubbles:true}));
                document.querySelector('#s-search .lib-row a').click()""")
            await b.wait("document.querySelector('#s-search .lib-facts svg')", 10)
            await b.js("history.back()")
            await b.wait("document.querySelector('#s-search input')?.value==='create'", 10)
            assert not await b.js(r"performance.getEntriesByType('resource').some(e=>/api\/(flow|audit|map|jobs|source|refs)/.test(e.name))")
            await b.js("document.querySelector('[data-tab=notes]').click()")
            await b.wait("document.querySelector('#s-library .lib-row')", 10)
            await b.js("""[...document.querySelectorAll('#s-library button')].find(b=>b.textContent==='Relink').click();
                const pick=document.querySelector('dialog[open] select');pick.selectedIndex=1;
                document.querySelector('dialog[open] .pri').click()""")
            await b.wait("document.querySelector('#s-library').innerText.includes('Originally linked')", 10)
            await b.js("const scope=document.querySelector('#scopeSel');scope.value='manage';scope.dispatchEvent(new Event('change'))")
            await b.js("""document.querySelector('dialog[open] input').value='Checkout';
                document.querySelector('.lib-members input').click();document.querySelector('dialog[open] .pri').click()""")
            await b.wait("document.querySelectorAll('.ws-repos tbody tr').length===1 && !document.querySelector('#s-overview').hidden", 8)
            await b.js("location.hash='flow?repo=" + str(repos[0]) + "&q=create'")
            await b.wait("document.querySelector('[data-save-trace] button')", 15)
            await b.js("document.querySelector('[data-save-trace] button').click()")
            await b.wait("document.querySelector('[data-save-trace] a')", 5)
            await b.js("performance.clearResourceTimings();document.querySelector('[data-save-trace] a').click()")
            await b.wait("document.querySelector('#s-library .lcflow')", 10)
            assert not await b.js(r"performance.getEntriesByType('resource').some(e=>/api\/(flow|map|jobs|source|refs)\b/.test(e.name))")
            await b.js("location.hash='library?tab=runs'")
            await b.wait("document.querySelector('#s-library .lib-row')", 5)
            await b.js("performance.clearResourceTimings();document.querySelector('#s-library .lib-row a').click()")
            await b.wait("document.querySelector('#s-library .lcflow,#s-library .lib-facts')", 10)
            assert not await b.js(r"performance.getEntriesByType('resource').some(e=>/api\/(flow|map|jobs|source|refs)/.test(e.name))")
            await b.js("location.hash='crossrepo?repos=" + ",".join(map(str, repos)) + "'")
            await b.wait("document.querySelector('[data-architecture] svg')", 20)
            assert await b.js("document.querySelector('[data-architecture] table').innerText.includes('Shared table')")
            assert await b.js("document.querySelector('.xr-pick .mono').textContent.endsWith('store@v2')")
            saved_architecture = await b.js("location.href")
            await b.go("about:blank")
            await b.go(saved_architecture)
            await b.wait("document.querySelector('[data-architecture] svg')", 20)
            assert await b.js("document.querySelector('.xr-pick .mono').textContent.endsWith('store@v2')")
            await b.js("document.querySelector('[data-architecture] svg [role=button]').focus()")
            await b.call("Input.dispatchKeyEvent", type="keyDown", key="Enter")
            await b.wait("document.activeElement.matches('.arch-list details[open] summary')", 5)
            await b.call("Emulation.setDeviceMetricsOverride", width=390, height=770, deviceScaleFactor=1, mobile=False)
            await b.wait("getComputedStyle(document.querySelector('.arch-list td')).display==='block'", 5)
            await b.js("document.querySelector('#sectionsBtn').click()")
            assert await b.js("document.activeElement.dataset.s==='crossrepo'")
            await b.call("Input.dispatchKeyEvent", type="keyDown", key="Escape")
            await b.call("Input.dispatchKeyEvent", type="keyDown", key="k", modifiers=2)
            await b.wait("document.activeElement.id==='palQ'", 5)
            await b.js("document.activeElement.value='Notes';document.activeElement.dispatchEvent(new Event('input'))")
            await b.call("Input.dispatchKeyEvent", type="keyDown", key="Enter")
            await b.wait("document.querySelector('[data-tab=notes][aria-current]')", 5)
            for _ in range(2):
                previous = await b.js("document.documentElement.dataset.theme")
                await b.js("document.querySelector('#themeBtn').click()")
                assert await b.js("document.documentElement.dataset.theme") != previous
                assert await b.js("document.querySelectorAll('.side [aria-current=page]').length===1")
            assert not b.errors, b.errors
    try:
        asyncio.run(run())
    finally:
        httpd.shutdown()


def test_desktop_incremental_analysis_beta_is_opt_in(tmp_path, chrome):
    httpd = _serve_local(tmp_path, "", desktop=True)
    url = f"http://127.0.0.1:{httpd.server_port}/dashboard?app"
    toggle = "document.querySelector('dialog[open] #incrementalAnalysis')"

    async def check():
        async with websockets.connect(chrome, max_size=None) as ws:
            b = Browser(ws)
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            for expected in (False, True):
                await b.go(url)
                await b.wait("document.querySelector('#preferences')", 10)
                await b.js("document.querySelector('#preferences').click()")
                await b.wait(toggle, 5)
                assert await b.js(toggle + ".checked") is expected
                assert "Beta" in await b.js(toggle + ".closest('label').innerText")
                assert "Critical or High" in await b.js("document.querySelector('#reuseWarning').innerText")
                await b.js(toggle + ".click()")
                await b.wait("!" + toggle + ".disabled", 10)
                assert await b.js(toggle + ".checked") is not expected
                assert await b.js("fetch('api/workspace').then(r=>r.json()).then(x=>x.incremental_analysis)") is not expected
                await b.js("document.querySelector('dialog[open] .pri').click()")
                await b.wait("!document.querySelector('dialog[open]')", 5)
            assert not b.errors, b.errors

    try:
        asyncio.run(check())
    finally:
        httpd.shutdown()


def test_desktop_issue_report_opens_only_the_selected_destination(tmp_path, chrome, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    opened = []
    monkeypatch.setattr(serve.webbrowser, "open", lambda url, **opts: opened.append(url) or True)
    httpd = _serve_local(tmp_path, "", desktop=True)
    project = "https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer"
    address = "ankushsinghgandhi@gmail.com"
    dialog = "dialog[aria-label=\"Report an issue\"][open]"

    async def run():
        async with websockets.connect(chrome, max_size=None) as ws:
            b = Browser(ws)
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            await b.go(f"http://127.0.0.1:{httpd.server_port}/dashboard?app")
            await b.wait("document.querySelector('#reportIssue')", 10)
            await b.js("document.querySelector('#reportIssue').click()")
            await b.wait(f"document.querySelector('{dialog}')", 5)
            assert not opened
            assert await b.js(f"document.querySelector('{dialog}').innerText.includes('Public')")
            mail = urlsplit(await b.js("document.querySelector('.report-choice[href^=mailto]').href"))
            assert mail.scheme == "mailto" and mail.path == address
            email = parse_qs(mail.query)
            assert set(email) == {"subject", "body"} and "Steps to reproduce" in email["body"][0]
            assert str(tmp_path) not in email["body"][0]
            await b.js("Object.defineProperty(navigator, 'clipboard', {value:{writeText:async t=>window.copied=t}});"
                       "document.querySelector('.report-email button').click()")
            await b.wait("window.copied", 5)
            assert await b.js("window.copied") == address and not opened
            await b.js("document.querySelector('.report-choice[href^=https]').click()")
            await b.wait("performance.getEntriesByType('resource').some(e=>e.name.endsWith('/api/open'))", 10)
            assert opened == [project + "/issues/new/choose"]
            await b.js(f"document.querySelector('{dialog} .acts button').click();document.querySelector('#commands').click()")
            await b.js("const q=document.querySelector('#palQ');q.value='Report an issue';q.dispatchEvent(new Event('input'))")
            await b.wait("document.querySelector('#palList .cmd')?.innerText.includes('Report an issue')", 5)
            await b.js("document.querySelector('#palList li').click()")
            await b.wait(f"document.querySelector('{dialog}')", 5)
            assert await b.js(f"document.querySelector('{dialog} p a').href") == project + "/security/advisories/new"
            assert not b.errors, b.errors

    try:
        asyncio.run(run())
    finally:
        httpd.shutdown()


def test_desktop_resizes_layout_and_resumes_repository_maps(tmp_path, chrome, monkeypatch):
    from test_jobs import _post
    starts = []
    start = jobs_mod.Jobs._start

    def record(self, spec, key, who):
        starts.append((spec["kind"], spec["repo"], spec.get("branch")))
        return start(self, spec, key, who)

    monkeypatch.setattr(jobs_mod.Jobs, "_start", record)
    repos = [tmp_path / folder / "shop" for folder in ("backend", "orders")]
    httpd = _serve_local(tmp_path, "", desktop=True)
    url = f"http://127.0.0.1:{httpd.server_port}/dashboard?app"
    for repo in repos:
        _shop(repo)
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "init")
        assert _post(httpd, "/api/workspace", {"action": "add", "repo": str(repo)})[0] == 200

    async def run():
        async with websockets.connect(chrome, max_size=None) as ws:
            b = Browser(ws)
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            await b.go(url + "#overview")
            await b.wait("document.querySelector('.ws-tiles button')", 10)
            assert await b.js("new Set([...document.querySelectorAll('.ws-tiles .ico')].map(n=>getComputedStyle(n).color)).size") == 4
            assert await b.js("getComputedStyle(document.querySelector('.ws-tiles button')).borderRadius==='0px' && "
                              "getComputedStyle(document.querySelector('#addRepo')).borderRadius!=='0px'")
            # the summary strip and its columns are fixed; only the sidebar resizes
            assert not await b.js("document.querySelector('.ws-tiles .ws-divider,.ws-cols .ws-divider')")
            nav = "document.querySelector('#sections').offsetWidth"

            async def drag(selector, distance):
                x, y = await b.js("(()=>{const r=document.querySelector('" + selector +
                                  "').getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]})()")
                await b.call("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", buttons=1, clickCount=1)
                await b.call("Input.dispatchMouseEvent", type="mouseMoved", x=x+distance, y=y, button="left", buttons=1)
                await b.call("Input.dispatchMouseEvent", type="mouseReleased", x=x+distance, y=y, button="left", clickCount=1)

            await drag(".shell>.ws-divider", 32)
            assert await b.js(nav) == 252
            await b.call("Page.reload")
            await b.wait("document.querySelector('.ws-tiles button') && " + nav + "===252", 10)
            await b.js("document.querySelector('.shell>.ws-divider').dispatchEvent(new MouseEvent('dblclick'))")
            assert await b.js(nav) == 220
            await b.call("Emulation.setDeviceMetricsOverride", width=390, height=800, deviceScaleFactor=1, mobile=False)
            assert await b.js("[...document.querySelectorAll('.ws-divider')].every(n=>!n.offsetWidth)")
            assert await b.js("document.querySelector('main').scrollWidth===document.querySelector('main').clientWidth")
            await b.call("Emulation.setDeviceMetricsOverride", width=1300, height=720, deviceScaleFactor=1, mobile=False)

            await b.js("document.querySelector('[data-s=map]').click()")
            await b.wait("document.querySelectorAll('.ws-fallback .ws-repo-tabs a').length===2", 10)
            assert not starts
            await b.js("document.querySelector('.ws-fallback .ws-repo-tabs a').click()")
            ready = "document.querySelector('#mapRoot details.mv-ep')"
            current = "document.querySelector('#mapRoot .ws-repo-tabs [aria-current]')?.textContent"
            await b.wait(ready, 30)
            assert await b.js(current) == "backend/shop"
            await b.js("""{
                document.querySelector('#mapRoot [aria-label=Filter] button:nth-child(2)').click();
                document.querySelector('#mapRoot [aria-label="Entrypoint kind"] button:last-child').click();
                const field=document.querySelector('#mapRoot input[type=search]');
                field.value='orders';field.dispatchEvent(new Event('input'));
                document.querySelector('#mapRoot .mv-ep').open=true;
            }""")
            await b.wait("document.querySelector('#mapRoot [data-pin]')", 8)
            await b.js("document.querySelector('main').scrollTop=150")
            await b.js("document.querySelector('#mapRoot .ws-repo-tabs a:last-child').click()")
            await b.wait(current + "==='orders/shop' && " + ready, 30)
            assert await b.js("document.querySelector('#mapRoot input[type=search]').value") == ""
            await b.js("""{const input=document.querySelector('#mapRoot input[aria-label=Branch]');
                input.value='main';input.dispatchEvent(new Event('change'))}""")
            await b.wait("location.hash.includes('branch=main') && " + ready, 30)
            _write(repos[0], "new_module.py", "value = 1\n")
            await b.js("document.querySelector('#mapRoot .ws-repo-tabs a').click()")
            await b.wait(current + "==='backend/shop' && document.querySelector('#mapRoot [data-pin]')", 15)
            assert await b.js("document.querySelector('#mapRoot input[type=search]').value") == "orders"
            assert (await b.js("document.querySelector('#mapRoot [aria-label=Filter] [aria-pressed=true]').textContent")).startswith("Critical ")
            assert await b.js("document.querySelectorAll('#mapRoot [aria-label=\"Entrypoint kind\"] [aria-pressed=true]').length") == 1
            await b.wait("Math.abs(document.querySelector('main').scrollTop-150)<2", 5)
            assert await b.js("document.querySelector('#mapRoot [role=status]').textContent.includes('changed')")
            await b.js("document.querySelector('#mapRoot .ws-repo-tabs a:last-child').click()")
            await b.wait(current + "==='orders/shop' && location.hash.includes('branch=main') && " + ready, 15)
            assert await b.js("performance.getEntriesByType('resource').filter(e=>e.name.includes('cached=1')).length") >= 2
            assert starts == [("map", str(repos[0]), None), ("map", str(repos[1]), None), ("map", str(repos[1]), "main")]
            assert not b.errors, b.errors

    try:
        asyncio.run(run())
    finally:
        httpd.shutdown()


def test_desktop_review_uses_visible_branch_defaults_and_reach(tmp_path, chrome):
    from test_jobs import _post
    repos = [tmp_path / name for name in ("store", "billing", "orders")]
    repo = repos[0]
    for path in repos:
        _shop(path)
        _git(path, "init", "-q", "-b", "master")
        _git(path, "add", "-A")
        _git(path, "commit", "-qm", "init")
    _git(repo, "checkout", "-qb", "task_push_monitor")
    _write(repo, "orders/views.py", "from .models import Order\ndef create(request):\n    Order.objects.all().delete()\n")
    _git(repo, "commit", "-qam", "change endpoint")
    httpd = _serve_local(tmp_path, "", desktop=True)
    url = f"http://127.0.0.1:{httpd.server_port}/dashboard?app#impact"
    root = "document.querySelector('#impactRoot')"
    status = root + ".querySelector('[role=status]').textContent"
    run_review = root + ".querySelector('[data-g=run-review]').click()"

    async def run():
        async with websockets.connect(chrome, max_size=None) as ws:
            b = Browser(ws)
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            await b.go(url)
            await b.wait(f"{root}.querySelector('[aria-label=Base]')?.value==='master' && "
                         f"{root}.querySelector('[aria-label=Head]')?.value==='task_push_monitor' && "
                         f"{root}.querySelectorAll('.ip-others input').length===2", 10)
            assert await b.js("document.querySelector('#scopeSel').value") == str(repo)
            # Neither preselected branch emits a change event when the async refs arrive.
            await b.js(f"{root}.querySelectorAll('.ip-others input').forEach(box=>box.click())")
            await b.js(run_review)
            assert "pick a repo" not in (await b.js(status)).lower()
            await b.wait(f"{root}.querySelector('.verdict .big')", 30)
            query = await b.js("Object.fromEntries(new URLSearchParams(location.hash.split('?')[1]))")
            assert (query["repo"], query["base"], query["head"]) == (str(repo), "master", "task_push_monitor")
            assert set(query["others"].split(",")) == set(map(str, repos[1:]))

            # Clearing one selector must not reuse the last report's branch.
            await b.js("""{const head=document.querySelector('#impactRoot [aria-label=Head]');
                head.value='';head.dispatchEvent(new Event('change'))}""")
            await b.js(run_review)
            assert "head branch" in (await b.js(status)).lower()
            assert await b.js("document.activeElement.name") == "head"
            await b.js("""{const head=document.activeElement;
                head.value='task_push_monitor';head.dispatchEvent(new Event('change', {bubbles:true}))}""")
            assert "head branch" not in (await b.js(status)).lower()
            assert not b.errors, b.errors

    try:
        for path in repos:
            assert _post(httpd, "/api/workspace", {"action": "add", "repo": str(path)})[0] == 200
        assert _post(httpd, "/api/workspace", {"action": "scope", "repo": str(repo)})[0] == 200
        asyncio.run(run())
    finally:
        httpd.shutdown()
