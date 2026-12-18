"""Tier 1 #2 — the two precision upgrades:
  1. depth-2 follow: an outbound call two hops from the handler is still found.
  2. variable typing: `var = Model...; var.save()` names the table instead of `<instance>`.
"""
from conftest import BLOG, facts, by_route
from lenscheck.engine import analyze_repo


def _checkout():
    return by_route(analyze_repo(BLOG), "api/checkout")


def test_instance_save_resolves_to_model():
    f = facts(_checkout(), "e3_db_tables")
    assert "Order:write" in f            # order.save() resolved via var typing
    assert "<instance>:write" not in f   # no vague placeholder left


def test_depth2_external_call_found():
    # handler → CheckoutService().complete() → self._notify() → requests.post(WEBHOOK_URL)
    f = facts(_checkout(), "e4_external")
    assert any("requests.post" in x for x in f)
    assert any("WEBHOOK_URL" in x for x in f)


def test_depth1_still_works():
    # regression: the one-hop case (handler → PaymentService().charge() → requests.post) still resolves
    f = facts(by_route(analyze_repo(BLOG), "api/orders"), "e4_external")
    assert any("PAYMENT_URL" in x for x in f)


def test_urllib_string_helpers_are_not_external_calls(tmp_path):
    # urlencode/parse_qsl/quote only build or parse a URL string; urlopen is the network call
    (tmp_path / "urls.py").write_text("from django.urls import path\nimport views\n"
                                      "urlpatterns = [path('go/', views.go)]\n")
    (tmp_path / "views.py").write_text(
        "import urllib\n"
        "def go(request):\n"
        "    q = urllib.parse.urlencode({'a': 1})\n"
        "    p = urllib.parse.parse_qsl(q)\n"
        "    return urllib.request.urlopen('https://api.example.com/x?' + urllib.parse.quote(q))\n")
    f = facts(by_route(analyze_repo(str(tmp_path)), "go/"), "e4_external")
    assert any("urllib.urlopen" in x for x in f), f
    assert not any(h in x for x in f for h in ("urlencode", "parse_qsl", "quote")), f


def test_secret_in_an_external_url_is_redacted(tmp_path):
    # a key hardcoded in a URL literal must not be copied into the report (it ends up in PR comments)
    fake = "AIza" + "x" * 35
    (tmp_path / "urls.py").write_text("from django.urls import path\nimport views\n"
                                      "urlpatterns = [path('go/', views.go)]\n")
    (tmp_path / "views.py").write_text(
        "import requests\n"
        "def go(request):\n"
        f"    requests.get('https://maps.googleapis.com/x?key={fake}&input=' + request.GET['q'])\n"
        "    requests.post('https://crm.example.com/Lead.Capture?accessKey=u4ccess&secretKey=s3cretk&mode=1')\n"
        "    requests.post(f'https://accounts.example.com/oauth/token?refresh_token=1000.r3fresh&client_id={cid}')\n"
        "    return requests.get('https://api.example.com/y?token=s3cr3t&page=2')\n")
    f = facts(by_route(analyze_repo(str(tmp_path)), "go/"), "e4_external")
    text = " ".join(f)
    assert not any(s in text for s in (fake, "s3cr3t", "u4ccess", "s3cretk", "1000.r3fresh")), f
    assert "accessKey=<redacted>&secretKey=<redacted>&mode=1" in text and "client_id={cid}" in text, f
    assert "maps.googleapis.com/x?key=<redacted>&input=" in text and "token=<redacted>&page=2" in text, f
