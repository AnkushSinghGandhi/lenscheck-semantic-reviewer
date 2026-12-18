"""A generic view whose action method is replaced (`create()`, `update()`, `form_valid()`) does what its override does,
not what the generic action would: label-studio's StorageValidateAPI(CreateAPIView) overrides create() to validate
without saving, so it writes nothing. An override that calls super(), or saves the object itself
(`form.save()`, `serializer.save()`), still writes the view's model."""
from lenscheck.engine import analyze_repo


def _write(root, rel, src):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)


def test_an_overridden_generic_action_replaces_the_implicit_write(tmp_path):
    r = tmp_path / "svc"
    _write(r, "app/models.py", "from django.db import models\nclass Storage(models.Model): pass\n"
           "class Audit(models.Model): pass\n")
    _write(r, "app/serializers.py", "from rest_framework import serializers\nfrom .models import Storage\n"
           "class StorageSerializer(serializers.ModelSerializer):\n    class Meta:\n        model = Storage\n"
           "        fields = '__all__'\n")
    _write(r, "app/views.py",
           "from rest_framework import generics\nfrom django.views.generic import CreateView\n"
           "from .models import Storage, Audit\nfrom .serializers import StorageSerializer\n"
           "class ValidateBase(generics.CreateAPIView):\n"
           "    def create(self, request, *a, **k):\n        Audit.objects.filter(pk=1).exists()\n        return None\n"
           "class Validate(ValidateBase):\n    serializer_class = StorageSerializer\n"
           "class Logged(generics.CreateAPIView):\n    serializer_class = StorageSerializer\n"
           "    def create(self, request, *a, **k):\n        Audit.objects.create()\n"
           "        return super().create(request, *a, **k)\n"
           "class Rename(generics.UpdateAPIView):\n    serializer_class = StorageSerializer\n"
           "    def update(self, request, *a, **k):\n        return None\n"
           "class NewStorage(CreateView):\n    model = Storage\n    fields = '__all__'\n"
           "    def form_valid(self, form):\n        Audit.objects.create()\n        return None\n"
           "class EditStorage(CreateView):\n    model = Storage\n    fields = '__all__'\n"
           "    def form_valid(self, form):\n        obj = form.save(commit=False)\n        obj.save()\n"
           "        return None\n"
           "class Import(generics.CreateAPIView):\n    serializer_class = StorageSerializer\n"
           "    def post(self, *a, **k):\n        return super().post(*a, **k)\n"
           "    def create(self, request, *a, **k):\n        Audit.objects.create()\n        return None\n"
           "class AttachBase(generics.ListCreateAPIView):\n"
           "    def post(self, request, *a, **k):\n        return self.attach(request)\n"
           "    def attach(self, request):\n        return None\n"
           "class AttachOnly(AttachBase):\n    serializer_class = StorageSerializer\n"
           "    def post(self, request, *a, **k):\n        return super().post(request, *a, **k)\n")
    _write(r, "app/urls.py", "from django.urls import path\nfrom . import views\nurlpatterns = [\n"
           "    path('validate/', views.Validate.as_view()), path('logged/', views.Logged.as_view()),\n"
           "    path('rename/', views.Rename.as_view()), path('new/', views.NewStorage.as_view()),\n"
           "    path('edit/', views.EditStorage.as_view()), path('import/', views.Import.as_view()),\n"
           "    path('attach/', views.AttachOnly.as_view())]\n")
    eps = {e.route: {x.split(" @ ")[0].replace(" (via call)", "") for x in e.e3_db_tables.items}
           for e in analyze_repo(str(r))}
    assert "Storage:write" not in eps["validate/"] and "Audit:read" in eps["validate/"], eps["validate/"]
    assert {"Storage:write", "Audit:write"} <= eps["logged/"], eps["logged/"]          # super() keeps the save
    assert "Storage:write" not in eps["rename/"], eps["rename/"]
    assert "Storage:write" not in eps["new/"] and "Audit:write" in eps["new/"], eps["new/"]
    assert "Storage:write" in eps["edit/"], eps["edit/"]                               # form.save() without super()
    assert "Audit:write" in eps["import/"], eps["import/"]          # post() calls super().post(): create() runs
    assert "Storage:write" not in eps["attach/"], eps["attach/"]    # super().post() reaches a repo post(): attach only
