"""Many repos on one dashboard: pick one and see its apps — so each repo keeps its app-level data."""
from lenscheck.server import dashboard
from test_dashboard import _billing, _shop


def test_multi_repo_refresh_keeps_each_repos_app_level_tables(tmp_path):
    shop, billing = tmp_path / "shop", tmp_path / "billing"
    _shop(shop)
    _billing(billing)
    data = dashboard.refresh([str(shop), str(billing)], str(tmp_path / "out"))
    assert data["unit"] == "repo"

    s = next(r for r in data["repos"] if r["name"] == "shop")
    orders = next(t for t in s["app_tables"] if t["table"] == "orders")
    assert orders["units"] == ["orders", "reports"] and orders["shared"] is True    # inside shop, by app
    assert {a["app"] for a in s["apps"]} == {"orders", "reports"}

    # the cross-repo view is unchanged: `orders` is shared between the two repos
    cross = next(t for t in data["tables"] if t["table"] == "orders")
    assert cross["units"] == ["billing", "shop"]


def test_a_single_repo_needs_no_extra_copy(tmp_path):
    shop = tmp_path / "shop"
    _shop(shop)
    data = dashboard.refresh([str(shop)], str(tmp_path / "out"))
    assert data["unit"] == "app" and "app_tables" not in data["repos"][0]          # `tables` already is by app


# ---- the page: scope = one repo renders like a single-repo dashboard ----------------------

import json
import os
import re
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _page():
    with open(os.path.join(HERE, "lenscheck", "web", "dashboard.html"), encoding="utf-8") as f:
        return f.read()


def test_the_page_has_a_repo_scope_and_search_everywhere():
    page = _page()
    for s in ('id="scopeSel"', 'id="crumb"', "function scopedData", "function setScope", "function matchQ",
              'id="scoreSearch"', 'id="tableQ"', 'id="piiQ"', 'id="invQ"', 'id="setRepoQ"', 'id="accQ"', 'id="monQ"',
              "RAW"):
        assert s in page, s


RAW = {
    "schema": 1, "unit": "repo", "name": "acme", "generated_at": "2026-12-10T00:00:00Z",
    "totals": {"repos": 2, "endpoints": 5, "crit": 2, "high": 1, "med": 0, "low": 2, "open_writes": 1, "pii": 1},
    "repos": [
        {"name": "shop", "total": 3, "counts": {"crit": 2, "high": 1, "med": 0, "low": 0}, "open_writes": 1,
         "pii_count": 1, "error": None,
         "apps": [{"app": "orders", "total": 2}, {"app": "reports", "total": 1}],
         "app_tables": [{"table": "orders", "units": ["orders", "reports"], "shared": True}]},
        {"name": "billing", "total": 2, "counts": {"crit": 0, "high": 0, "med": 0, "low": 2}, "open_writes": 0,
         "pii_count": 0, "error": None, "apps": [{"app": "invoices", "total": 2}], "app_tables": []},
        {"name": "broken", "error": "not a directory"}],
    "tables": [{"table": "orders", "units": ["billing", "shop"], "shared": True}],
    "api_links": [{"from": "shop", "to": "billing"}], "task_links": [],
    "egress": [{"dest": "stripe.com", "repos": ["shop"]}, {"dest": "x.com", "repos": ["billing"]}],
    "pii": [{"repo": "shop", "route": "orders/"}, {"repo": "billing", "route": "inv/"}],
    "flows": [{"repo": "shop", "route": "orders/"}, {"repo": "billing", "route": "inv/"}],
    "journeys": [{"repo": "shop", "name": "checkout"}],
    "prs": [{"repo": "shop", "number": 1}, {"repo": "billing", "number": 2}],
    "trend": [{"date": "2026-11-24", "repos": {"billing": {"crit": 0}}},
              {"date": "2026-12-01", "repos": {"shop": {"crit": 1, "high": 1}, "billing": {"crit": 0}}},
              {"date": "2026-12-08", "repos": {"shop": {"crit": 2, "high": 1}}}],
    "alerts": [{"text": "a"}], "digest": "d", "settings": {"prs": 30}, "viewer": {"caps": ["view"]},
}


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_scoped_data_is_one_repo_shaped_like_a_single_repo_dashboard():
    page = _page()
    fns = [re.search(r"function %s\(.*?\n\}" % n, page, re.S) for n in ("scopedData", "matchQ")]
    assert all(fns), "scopedData and matchQ must be top-level functions ending with a closing brace on its own line"
    js = "\n".join(f.group(0) for f in fns) + "\nconst RAW=" + json.dumps(RAW) + ";\n" + """
const s=scopedData(RAW,"shop");
console.log(JSON.stringify({
  same: scopedData(RAW,"nope")===RAW, sameBroken: scopedData(RAW,"broken")===RAW,
  unit:s.unit, name:s.name, repos:s.repos.map(r=>r.name), tables:s.tables, totals:s.totals,
  pii:s.pii.length, flows:s.flows.length, journeys:s.journeys.length, prs:s.prs.length,
  links:s.api_links.length, egress:s.egress.map(e=>e.dest),
  trend:s.trend.map(p=>[p.date,(p.totals||{}).crit]),
  kept:[s.alerts.length,s.digest,s.settings.prs,s.viewer.caps[0]],
  nullPrs: scopedData(Object.assign({},RAW,{prs:null}),"shop").prs,
  q:[matchQ("","x"), matchQ("ORD","orders/",null), matchQ("zz","orders"), matchQ("ship",undefined,["shop","ship"])]
}));"""
    got = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert got["same"] and got["sameBroken"]                            # unknown / failed repo → unchanged
    assert (got["unit"], got["name"], got["repos"]) == ("app", "shop", ["shop"])
    assert got["tables"] == RAW["repos"][0]["app_tables"]               # app-level tables inside the repo
    assert got["totals"] == {"repos": 1, "endpoints": 3, "crit": 2, "high": 1, "med": 0, "low": 0,
                             "open_writes": 1, "pii": 1}
    assert (got["pii"], got["flows"], got["journeys"], got["prs"], got["links"]) == (1, 1, 1, 1, 0)
    assert got["egress"] == ["stripe.com"]
    assert got["trend"] == [["2026-11-24", None], ["2026-12-01", 1], ["2026-12-08", 2]]
    assert got["kept"] == [1, "d", 30, "view"] and got["nullPrs"] is None
    assert got["q"] == [True, True, False, True]
