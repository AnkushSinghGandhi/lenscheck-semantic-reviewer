"""`M = apps.get_model("shop", "Order")`: the variable holds the Order model, so what runs through it names Order's
table, whatever the variable is called. A name that isn't a literal, or isn't a repo model, stays unresolved."""
import pytest

from lenscheck.engine import analyze_repo


def _tables(root, body):
    """What a view with this body does to the database, as `Table:kind`."""
    app = root / "shop"
    app.mkdir()
    (app / "models.py").write_text("from django.db import models\nclass Order(models.Model): pass\n"
                                   "class Note(models.Model): pass\nclass NotAModel: pass\n")
    (app / "views.py").write_text("from django.apps import apps\nfrom django.http import JsonResponse\n"
                                  "from django.shortcuts import get_object_or_404\ndef view(request):\n"
                                  + "".join(f"    {line}\n" for line in body) + "    return JsonResponse({})\n")
    (app / "urls.py").write_text("from django.urls import path\nfrom . import views\n"
                                 "urlpatterns = [path('v/', views.view)]\n")
    ep, = analyze_repo(str(root))
    return {x.split(" @ ")[0] for x in ep.e3_db_tables.items}


LOAD = 'M = apps.get_model("shop", "Order")'


@pytest.mark.parametrize("body, expected", [
    ([LOAD, 'M.objects.filter(status="open").update(status="closed")'], {"Order:write"}),
    (['model = apps.get_model("shop", "Order")', "model.objects.create(total=1)"], {"Order:write"}),
    ([LOAD, "row = M.objects.get(pk=1)", "row.save()"], {"Order:read", "Order:write"}),
    ([LOAD, "row = M(total=1)", "row.save()"], {"Order:write"}),
    ([LOAD, "row = get_object_or_404(M, pk=1)", "row.delete()"], {"Order:read", "Order:write"}),
    # the variable has the name of another model
    (['Order = apps.get_model("shop", "Note")', "Order.objects.create(text='x')"], {"Note:write"}),
    # one-string "app.Model" form
    (['M = apps.get_model("shop.Order")', "M.objects.create(total=1)"], {"Order:write"}),
    # keyword model_name form
    (['M = apps.get_model("shop", model_name="Order")', "M.objects.create(total=1)"], {"Order:write"}),
])
def test_a_model_loaded_by_name_is_resolved(tmp_path, body, expected):
    assert _tables(tmp_path, body) == expected


@pytest.mark.parametrize("body", [
    ['M = apps.get_model("shop", request.GET["model"])'],
    ['M = apps.get_model("shop", "Ghost")'],
    ['M = apps.get_model("shop", "NotAModel")'],
    ['M = registry.get_model("shop", "Order")'],
    [LOAD, 'M = apps.get_model("shop", request.GET["model"])'],         # rebound to an unknown model
    # one-string form must still refuse unknown / malformed / runtime names
    ['M = apps.get_model("shop.Ghost")'],
    ['M = apps.get_model("a.b.C")'],
    ['M = apps.get_model(name)'],
])
def test_anything_else_is_not_guessed(tmp_path, body):
    tables = _tables(tmp_path, body + ["M.objects.create(total=1)"])
    assert tables and not any(t.startswith(("Order:", "Ghost:", "NotAModel:")) for t in tables), tables
