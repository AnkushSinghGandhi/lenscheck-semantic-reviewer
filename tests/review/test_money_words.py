"""Conservative money-word matching preserves risk on compound names."""
from types import SimpleNamespace

import pytest

from lenscheck.engine import analyze_repo
from lenscheck.review.diff import HIGH, LOW, MED, _money, diff, endpoint_risk
from test_blast import mk


@pytest.mark.parametrize("route", [
    "api/payments/", "api/payment-gateway/", "api/paymentintent/", "api/paymentgateway/",
    "checkout/orderconfirm/", "api/orders/<id>/refund", "api/invoices/send", "api/coupons",
    "api/rechargeAccount", "api/syncPaymentStatus", "api/APIOrderConfirm",
    "api/prepayment/", "api/preorder/", "shop/reorder/", "api/einvoice/",
    "api/subscriptionpayment/", "api/reorder-widgets/", "api/reorderWidgets",
    "api/borDerPayment/", "api/orDer/", "api/recorderpayment/",
    "api/border-styles/prepayment",
])
def test_real_money_paths_stay_high(route):
    ep = mk(route, "View", auth="IsAuthenticated")
    assert endpoint_risk(ep)[0] == HIGH


@pytest.mark.parametrize("route", ["api/border-styles/", "api/borderStyles", "api/borders/",
                                  "api/recorder/", "api/disorder/", "api/border/recorder"])
def test_explicit_non_money_words_do_not_raise_rank(route):
    ep = mk(route, "View", auth="IsAuthenticated")
    assert endpoint_risk(ep)[0] == LOW


@pytest.mark.parametrize("route, expected", [
    ("api/paymentintent/", HIGH), ("checkout/orderconfirm/", HIGH),
    ("api/reorder-widgets/", HIGH), ("api/border-styles/", MED),
    ("api/prepayment/", HIGH), ("shop/reorder/", HIGH), ("api/einvoice/", HIGH),
    ("api/subscriptionpayment/", HIGH), ("api/coupons/apply", HIGH),
    ("api/invoices/send", HIGH),
])
def test_new_external_call_uses_compound_aware_matching(route, expected):
    base = mk(route, "View", auth="IsAuthenticated")
    head = mk(route, "View", auth="IsAuthenticated", ext=["requests.post -> example.com"])
    assert diff([base], [head])[0]["sev"] == expected


def test_case_is_preserved_for_real_celery_job_names(tmp_path):
    files = {
        "app/__init__.py": "",
        "app/models.py": "from django.db import models\nclass Item(models.Model):\n    pass\n",
        "app/tasks.py": (
            "from celery import shared_task\nfrom .models import Item\n"
            "@shared_task\ndef syncPaymentStatus():\n    Item.objects.create()\n"
            "@shared_task\ndef reorderWidgets():\n    Item.objects.create()\n"
            "@shared_task\ndef processprepayment():\n    Item.objects.create()\n"
            "@shared_task\ndef syncpaymentstatus():\n    Item.objects.create()\n"
            "@shared_task\ndef recorder():\n    Item.objects.create()\n"
        ),
    }
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    jobs = {ep.handler: ep for ep in analyze_repo(str(tmp_path)) if ep.kind == "task"}
    assert endpoint_risk(jobs["syncPaymentStatus"])[0] == HIGH
    assert endpoint_risk(jobs["reorderWidgets"])[0] == HIGH
    assert endpoint_risk(jobs["processprepayment"])[0] == HIGH
    assert endpoint_risk(jobs["syncpaymentstatus"])[0] == HIGH
    assert endpoint_risk(jobs["recorder"])[0] == MED


def test_repo_config_money_word_still_raises_rank_with_explanation():
    ep = SimpleNamespace(money_word="wallet")
    assert _money(ep, "api/border-styles/") == (True, " (wallet: a money word from your config)")
    assert _money(ep, "api/paymentIntent/") == (True, "")
