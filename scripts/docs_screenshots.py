#!/usr/bin/env python3
"""Re-take the docs' screenshots (docs/images/readme) from a public demo org, so each release can redo them.

    pip install websockets          # and Google Chrome or Chromium
    python3 scripts/docs_screenshots.py [--out docs/images/readme] [--work DIR] [--only hosted,local,diagrams]

hosted    `lenscheck dashboard serve` on the acme demo org (scripts/demo_org.py, local bare remotes, 10 commits of
          history): dashboard-overview, -shared, -pii, -inv, -settings, -drill and review-ui
local     `lenscheck serve` on a working copy of acme/shop with a saved journey and an uncommitted endpoint:
          local-impact, local-flow
diagrams  the sections of docs/images/readme/diagrams.html: diagram-how, -ladder, -team, -lens

The local shots show the work dir in their repo field, so it defaults to a neutral <tmp>/lenscheck-demo. The org is
built from the scripts/demo-patches patches and tests/fixtures/blog: no company code. pr-comment.png and repo-map.png are not made here.
"""
import argparse
import asyncio
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from urllib.parse import urlencode

import websockets

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import demo_org  # noqa: E402

SRC = demo_org.SRC
MARK = ".made-by-docs-screenshots"          # a work dir without it is not ours to wipe
POLICY = {"version": 1, "monitor": ["acme/shop", "acme/insta", "acme/billing"],
          "default": {"runner": "actions", "rules": [{"base": "main", "fail_on": "violation"},
                                                      {"base": "*", "fail_on": "crit"}]},
          "repos": {"acme/insta": {"runner": "bot", "rules": [{"base": "*", "fail_on": "none"}]}},
          "access": {"viewer": ["acme"], "engineer": ["acme:eng"], "security": ["acme:security"],
                     "lead": ["acme:leads"], "admin": ["acme:platform"]}}
REFUND = '''

class RefundView(APIView):
    """Refund an order (work in progress, not committed yet)."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        order = Order.objects.get(pk=request.data["order"])
        order.status = "refunded"
        order.save()
        return Response({"ok": True})
'''


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run(*a, cwd=None, env=None):
    return subprocess.run(a, cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout


def start(argv, cwd, log, **env):
    """`python -m lenscheck <argv>` on a free port, once /healthz answers."""
    p = port()
    proc = subprocess.Popen([sys.executable, "-m", "lenscheck", *argv, "--no-open", "--port", str(p)], cwd=cwd,
                            env=dict(os.environ, PYTHONPATH=SRC, **env), stdout=open(log, "w"), stderr=subprocess.STDOUT)
    for _ in range(120):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{p}/healthz")
            return proc, f"http://127.0.0.1:{p}"
        except Exception:
            time.sleep(0.25)
    proc.terminate()
    raise SystemExit(f"server did not start:\n{open(log).read()}")


class Browser:
    """Headless Chrome over the DevTools protocol, 1440 wide at 2x."""

    def __init__(self, ws, out):
        self.ws, self.out, self.n, self.errors, self.missing = ws, out, 0, [], []

    async def call(self, method, **params):
        self.n += 1
        i = self.n
        await self.ws.send(json.dumps({"id": i, "method": method, "params": params}))
        while True:
            r = json.loads(await self.ws.recv())
            if r.get("method") == "Runtime.exceptionThrown":
                self.errors.append(r["params"]["exceptionDetails"].get("exception", {}).get("description", "?")[:200])
            if r.get("id") == i:
                return r.get("result", {})

    async def js(self, expr):
        r = await self.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        return r.get("result", {}).get("value")

    async def wait(self, expr, secs=60):
        for _ in range(secs * 4):
            if await self.js(f"!!({expr})"):
                return True
            await asyncio.sleep(0.25)
        return False

    async def go(self, hash_, ready, secs=60):
        await self.js(f"location.hash={json.dumps(hash_)}")
        return await self.wait(ready, secs)

    async def shot(self, name, height, ok=True, clip=None):
        """Save <out>/<name>.png of the top of the page (or `clip`); a view that never got ready is reported."""
        if not ok:
            self.missing.append(name)
            return
        await self.call("Emulation.setDeviceMetricsOverride", width=1440, height=height, deviceScaleFactor=2, mobile=False)
        await self.js("window.scrollTo(0,0)")
        await asyncio.sleep(0.8)
        data = (await self.call("Page.captureScreenshot", format="png", **({"clip": clip} if clip else {})))["data"]
        with open(os.path.join(self.out, name + ".png"), "wb") as f:
            f.write(base64.b64decode(data))
        print("shot", name)


def hosted_data(work):
    """The demo org pushed to local bare remotes and refreshed into a dashboard (10 commits of history)."""
    demo_org.build(work)
    for r in ("shop", "insta", "billing"):
        run("git", "clone", "-q", "--bare", f"{work}/acme/{r}", f"{work}/remotes/acme/{r}.git")
    os.makedirs(f"{work}/hosted", exist_ok=True)
    with open(f"{work}/hosted/policy.json", "w") as f:
        json.dump(POLICY, f, indent=2)
    env = dict(os.environ, PYTHONPATH=SRC, LENSCHECK_GIT_BASE=f"file://{work}/remotes/")
    run(sys.executable, "-m", "lenscheck", "dashboard", "refresh", "--clone-dir", f"{work}/hosted/repos",
        "--out", f"{work}/hosted/dash", "--policy", f"file:{work}/hosted/policy.json", "--name", "acme",
        "--backfill", "10", env=env)


async def shoot_hosted(b, work):
    # a relative policy path, so Settings shows `file:policy.json` and not the work dir
    proc, base = start(["dashboard", "serve"], f"{work}/hosted", f"{work}/hosted.log",
                       LENSCHECK_DASHBOARD_DIR=f"{work}/hosted/dash", LENSCHECK_POLICY="file:policy.json",
                       LENSCHECK_CLONE_DIR=f"{work}/hosted/repos", LENSCHECK_ALLOWED_ORGS="acme",
                       LENSCHECK_GIT_BASE=f"file://{work}/remotes/")
    try:
        await b.call("Page.navigate", url=base + "/dashboard#overview")
        await b.shot("dashboard-overview", 890, await b.wait("document.querySelector('#s-overview svg')", 30))
        await b.shot("dashboard-shared", 780, await b.go("shared", "document.querySelector('#s-shared tbody tr')"))
        await b.shot("dashboard-pii", 700, await b.go("pii", "document.querySelector('#s-pii tbody tr')"))
        await b.shot("dashboard-inv", 560, await b.go("inv", "document.querySelector('#s-inv table')"))
        await b.shot("dashboard-settings", 940, await b.go("settings", "document.querySelector('#s-settings table')"))
        ok = await b.go("overview", "document.querySelectorAll('#scoreboard .more').length >= 3")
        if ok:   # each repo's ⋯ opens its map, findings and rules
            await b.js("document.querySelector('#scoreboard .more').click()")
        await b.shot("dashboard-drill", 620, ok)
        ok = await b.go("impact?repo=acme/shop&base=main&head=feature/customer-analytics",
                        "document.querySelector('#impactRoot .verdict .big')", 240)
        if ok:
            await b.js("document.querySelector('#impactRoot tr.ip-row .xbtn').click()")
            ok = await b.wait("document.querySelector('#impactRoot .ip-detail svg.lc-graph')", 20)
        await b.shot("review-ui", 1060, ok)
    finally:
        proc.terminate()


def local_repo(work):
    """A working copy of acme/shop: PR #128's branch, a saved journey, and an endpoint git doesn't have yet."""
    shop = f"{work}/shop"
    run("git", "clone", "-q", f"{work}/acme/shop", shop)
    run("git", "branch", "-q", "feature/customer-analytics", "origin/feature/customer-analytics", cwd=shop)
    run("git", "remote", "remove", "origin", cwd=shop)
    os.makedirs(f"{shop}/.flows")
    with open(f"{shop}/.flows/checkout.json", "w") as f:
        json.dump({"title": "Place an order, then list them",
                   "steps": [{"name": "Place", "entries": ["OrderCreateView.post"]},
                             {"name": "List", "entries": ["OrderListView.get"]}]}, f)
    with open(f"{shop}/shop/views.py", "a") as f:
        f.write(REFUND)
    urls = f"{shop}/shop/urls.py"
    src = open(urls).read()
    old = '    path("orders/list", views.OrderListView.as_view()),\n'
    assert old in src, "the shop demo's urls.py changed: update local_repo()"
    with open(urls, "w") as f:
        f.write(src.replace(old, old + '    path("orders/refund", views.RefundView.as_view()),\n'))
    return shop


async def shoot_local(b, work):
    shop = local_repo(work)
    os.makedirs(f"{work}/home", exist_ok=True)
    os.makedirs(f"{work}/emptydash", exist_ok=True)
    proc, base = start(["serve", "--repo", shop, "--invariants", f"{shop}/.lenscheck/invariants.json"], work,
                       f"{work}/local.log", LENSCHECK_DASHBOARD_DIR=f"{work}/emptydash", HOME=f"{work}/home")
    try:
        await b.call("Page.navigate", url=base + "/dashboard#impact?" + urlencode(
            {"repo": shop, "base": "main", "head": "feature/customer-analytics"}))
        ok = await b.wait("document.querySelector('#impactRoot .verdict .big')", 240)
        if ok:
            await b.js("document.querySelector('#impactRoot tr.ip-row .xbtn').click()")
            ok = await b.wait("document.querySelector('#impactRoot .ip-detail svg.lc-graph')", 20)
        await b.shot("local-impact", 1060, ok)
        await b.shot("local-flow", 1000, await b.go("flow?" + urlencode({"repo": shop, "journey": "checkout.json"}),
                                                    "document.querySelector('#flowRoot [data-f=title]')", 240))
    finally:
        proc.terminate()


async def shoot_diagrams(b):
    page = os.path.join(SRC, "docs", "images", "readme", "diagrams.html")
    for sid in ("how", "ladder", "team", "lens"):
        await b.call("Emulation.setDeviceMetricsOverride", width=1400, height=1200, deviceScaleFactor=2, mobile=False)
        await b.call("Page.navigate", url=f"file://{page}#{sid}")
        await asyncio.sleep(1.5)
        rect = await b.js("JSON.stringify(document.querySelector('section:target').getBoundingClientRect())")
        r = json.loads(rect) if rect else None
        await b.shot(f"diagram-{sid}", 1200, bool(r), clip=r and {"x": r["x"], "y": r["y"], "width": r["width"],
                                                                     "height": r["height"], "scale": 1})


async def shoot(cdp, args):
    async with websockets.connect(cdp, max_size=None) as ws:
        b = Browser(ws, args.out)
        await b.call("Runtime.enable")
        await b.call("Page.enable")
        if "hosted" in args.only:
            await shoot_hosted(b, args.work)
        if "local" in args.only:
            await shoot_local(b, args.work)
        if "diagrams" in args.only:
            await shoot_diagrams(b)
        return b


def main():
    ap = argparse.ArgumentParser(description="Re-take the docs' screenshots from a public demo org.")
    ap.add_argument("--out", default=os.path.join(SRC, "docs", "images", "readme"))
    ap.add_argument("--work", default=os.path.join(tempfile.gettempdir(), "lenscheck-demo"))
    ap.add_argument("--only", default="hosted,local,diagrams", help="comma-separated: hosted, local, diagrams")
    args = ap.parse_args()
    args.work, args.out, args.only = os.path.abspath(args.work), os.path.abspath(args.out), set(args.only.split(","))
    if os.path.exists(args.work) and os.listdir(args.work) and not os.path.exists(os.path.join(args.work, MARK)):
        raise SystemExit(f"{args.work} exists and was not made by this script: pass another --work")
    if {"hosted", "local"} & args.only:
        shutil.rmtree(args.work, ignore_errors=True)
        os.makedirs(args.work)
        open(os.path.join(args.work, MARK), "w").close()
        hosted_data(args.work)                        # the local working copy is cloned from the org too
    os.makedirs(args.out, exist_ok=True)

    chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
    if not chrome:
        raise SystemExit("needs Google Chrome or Chromium on PATH")
    cp, profile = port(), tempfile.mkdtemp(prefix="lenscheck-chrome-")
    ch = subprocess.Popen([chrome, "--headless=new", "--no-sandbox", "--disable-gpu", f"--remote-debugging-port={cp}",
                           f"--user-data-dir={profile}", "--hide-scrollbars", "about:blank"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(80):
            try:
                pages = json.load(urllib.request.urlopen(f"http://127.0.0.1:{cp}/json"))
                cdp = next(t["webSocketDebuggerUrl"] for t in pages if t["type"] == "page")
                break
            except Exception:
                time.sleep(0.25)
        else:
            raise SystemExit("Chrome did not start")
        b = asyncio.run(shoot(cdp, args))
    finally:
        ch.terminate()
        shutil.rmtree(profile, ignore_errors=True)
    if b.errors or b.missing:
        raise SystemExit(f"not ready: {b.missing}; page errors: {b.errors}")
    print("done:", args.out)


if __name__ == "__main__":
    main()
