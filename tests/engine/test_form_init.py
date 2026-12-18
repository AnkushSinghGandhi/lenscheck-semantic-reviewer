"""A view that builds a Django form runs the form's __init__, and the field querysets set there are read when the
form renders or validates: `self.fields["topics"].queryset = Topic.objects.filter(...)` reads Topic."""
from lenscheck.engine import analyze_repo


def _write(root, rel, src):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)


def test_a_built_forms_init_querysets_are_read(tmp_path):
    r = tmp_path / "svc"
    _write(r, "app/models.py", "from django.db import models\nclass Topic(models.Model): pass\n"
           "class Tag(models.Model): pass\nclass Document(models.Model):\n    topics = models.ManyToManyField(Topic)\n")
    _write(r, "app/forms.py",
           "from django import forms\nfrom .models import Document, Topic, Tag\n"
           "class DocumentForm(forms.ModelForm):\n    class Meta:\n        model = Document\n        fields = ['topics']\n"
           "    def __init__(self, *args, **kwargs):\n        super().__init__(*args, **kwargs)\n"
           "        self.fields['topics'].queryset = Topic.objects.filter(visible=True)\n"
           "    def clean(self):\n        Tag.objects.filter(name='x').exists()\n        return super().clean()\n"
           "class Plain:\n    def __init__(self):\n        Tag.objects.all().delete()\n")
    _write(r, "app/views.py",
           "from .forms import DocumentForm, Plain\n"
           "def edit(request):\n    form = DocumentForm(request.POST)\n    if form.is_valid():\n        form.save()\n"
           "def show(request):\n    return DocumentForm()\n"
           "def other(request):\n    Plain()\n")
    _write(r, "app/urls.py", "from django.urls import path\nfrom . import views\n"
           "urlpatterns = [path('edit/', views.edit), path('show/', views.show), path('other/', views.other)]\n")
    eps = {e.route: {x.split(" @ ")[0].replace(" (via call)", "") for x in e.e3_db_tables.items}
           for e in analyze_repo(str(r))}
    assert eps["edit/"] == {"Document:write", "Tag:read", "Topic:read"}, eps["edit/"]
    assert eps["show/"] == {"Topic:read"}, eps["show/"]
    assert eps["other/"] == set(), eps["other/"]          # not a form: its constructor is still not followed
