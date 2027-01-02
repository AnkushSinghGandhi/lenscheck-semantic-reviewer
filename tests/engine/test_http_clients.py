"""A repo class that subclasses an HTTP client is one (sentry's SafeSession → Session → requests.Session): building
it, a function annotated to return it, and a parameter annotated with it all send outside. Local work on it
(`merge_environment_settings`) is not a call out, and sqlalchemy's `Session` is not an HTTP client."""
from lenscheck.engine import analyze_repo


def _write(root, rel, src):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)


def test_repo_http_clients(tmp_path):
    r = tmp_path / "svc"
    _write(r, "app/http.py", "from requests import Session as _Session\n"
           "class Session(_Session):\n    pass\n"
           "class SafeSession(Session):\n    pass\n"
           "def build_session() -> SafeSession:\n    return SafeSession()\n")
    _write(r, "app/client.py", "from .http import SafeSession, build_session\n"
           "class ApiClient:\n"
           "    def _send(self, session: SafeSession, req):\n        return session.send(req)\n"
           "    def get(self, path):\n        with build_session() as s:\n"
           "            s.merge_environment_settings(path, {}, None, None, None)\n"
           "            return self._send(s, path)\n")
    _write(r, "app/slack/requests/__init__.py", "")       # like sentry: a repo package that happens to be named requests
    _write(r, "app/store.py", "from objectstore_client import Session\n"     # sentry's objectstore: not HTTP to us
           "def get_store() -> Session:\n    return None\n")
    _write(r, "app/sa.py", "from sqlalchemy.orm import Session\n"
           "def rows(session: Session):\n    return session.get(1)\n")
    _write(r, "app/views.py", "from django.http import JsonResponse\nfrom .client import ApiClient\n"
           "from .http import SafeSession\nfrom .sa import rows\nfrom .store import get_store\nfrom . import http as h\n"
           "def hook(request):\n    SafeSession().post('https://hooks.example.com/x')\n    return JsonResponse({})\n"
           "def jira(request):\n    ApiClient().get('/x')\n    return JsonResponse({})\n"
           "def db(request):\n    rows(None)\n    return JsonResponse({})\n"
           "def blob(request):\n    s = get_store()\n    s.get('id')\n    return JsonResponse({})\n"
           "def mod(request):\n    h.SafeSession().get('https://x.example/y')\n    return JsonResponse({})\n")
    _write(r, "app/urls.py", "from django.urls import path\nfrom . import views\nurlpatterns = [\n"
           "    path('hook/', views.hook), path('jira/', views.jira), path('db/', views.db),\n"
           "    path('blob/', views.blob), path('mod/', views.mod)]\n")
    ext = {e.route: e.e4_external.items for e in analyze_repo(str(r))}
    assert any(x.startswith("requests.post -> https://hooks.example.com/x") for x in ext["hook/"]), ext["hook/"]
    assert any(x.startswith("requests.send") for x in ext["jira/"]), ext["jira/"]
    assert not any("merge_environment_settings" in x for x in ext["jira/"]), ext["jira/"]
    assert not ext["db/"], ext["db/"]
    assert not ext["blob/"], ext["blob/"]          # `-> Session` read where get_store is defined: objectstore's
    assert any(x.startswith("requests.get -> https://x.example/y") for x in ext["mod/"]), ext["mod/"]


def test_wrapped_http_annotations(tmp_path):
    r = tmp_path / "svc"
    annotations = ["Optional[requests.Session]", "typing.Optional[requests.Session]",
                   "Union[None, requests.Session]", "typing.Union[requests.Session, None]",
                   "requests.Session | None", "None | requests.Session", "list[requests.Session]"]
    _write(r, "app/views.py", "import requests, typing\nfrom typing import Optional, Union\n" + "".join(
        f"def view{i}(request, s: {ann} = None):\n    s.post('https://api.example.com/hook')\n"
        for i, ann in enumerate(annotations)))
    _write(r, "app/urls.py", "from django.urls import path\nfrom . import views\nurlpatterns = ["
           + ", ".join(f"path('{i}/', views.view{i})" for i in range(len(annotations))) + "]\n")
    ext = {e.route: e.e4_external.items for e in analyze_repo(str(r))}
    for i in range(6):
        assert any(x.startswith("requests.post -> https://api.example.com") for x in ext[f"{i}/"])
    assert not ext["6/"]


def test_twilio_external_calls(tmp_path):
    r = tmp_path / "svc"
    _write(r, "app/urls.py",
           "from django.urls import path\nfrom . import views\n"
           "urlpatterns = [path('notify/', views.notify), path('local/', views.local)]\n")
    _write(r, "app/views.py",
           "from twilio.rest import Client\n"
           "def notify(request):\n"
           '    Client(SID, TOKEN).messages.create(to=request.user.phone, body="Hello")\n'
           '    client = Client(SID, TOKEN)\n'
           '    client.calls.create(to=request.user.phone)\n'
           '    client.messages("SM123").fetch()\n'
           "def local(request):\n    LocalClient().messages.create()\n")
    ext = {e.route: e.e4_external.items for e in analyze_repo(str(r))}
    assert not ext["local/"]
    assert sorted(item.split(" @ ")[0] for item in ext["notify/"]) == [
        "twilio.calls.create -> ?",
        "twilio.messages.create -> ?",
        "twilio.messages.fetch -> SM123",
    ]


def test_slack_sdk_external_calls(tmp_path):
    r = tmp_path / "svc"
    _write(r, "app/urls.py",
           "from django.urls import path\nfrom . import views\n"
           "urlpatterns = [path('notify/', views.notify), path('local/', views.local)]\n")
    _write(r, "app/views.py",
           "from slack_sdk import WebClient as Slack\n"
           "def notify(request):\n"
           '    Slack(token=TOKEN).chat_postMessage(channel="#orders", text=request.user.email)\n'
           '    client = Slack(token=TOKEN)\n'
           '    client.files_upload_v2(file="report")\n'
           "def local(request):\n    LocalClient().messages.create()\n")
    ext = {e.route: e.e4_external.items for e in analyze_repo(str(r))}
    assert not ext["local/"]
    assert any(x.startswith("slack_sdk.chat_postMessage") for x in ext["notify/"]), ext["notify/"]
    assert any(x.startswith("slack_sdk.files_upload_v2") for x in ext["notify/"]), ext["notify/"]


def test_inline_client_calls(tmp_path):
    r = tmp_path / "svc"
    _write(r, "app/urls.py",
           "from django.urls import path\nfrom . import views\n"
           "urlpatterns = [path('send/', views.send), path('setup/', views.setup)]\n")
    _write(r, "app/views.py",
           "import boto3\n"
           "from django.core.mail import EmailMessage\n"
           "def send(request):\n"
           '    EmailMessage("s", "b", to=[request.user.email]).send()\n'
           '    boto3.client("s3").get_object(Bucket="b", Key="k")\n'
           "def setup(request):\n"
           "    return boto3.session.Session().get_credentials() is None\n")
    ext = {e.route: e.e4_external.items for e in analyze_repo(str(r))}
    assert any(x.startswith("mail.send -> email") for x in ext["send/"]), ext["send/"]
    assert any(x.startswith("boto3.get_object") for x in ext["send/"]), ext["send/"]
    assert not any(x.startswith("boto3.get_credentials") for x in ext["setup/"]), ext["setup/"]


def test_kafka_producers(tmp_path):
    """Publishing to Kafka sends data out, labelled with the topic. Only a producer imported from a Kafka library
    counts (kombu and repo code have a `Producer` too), and only the call that publishes."""
    r = tmp_path / "svc"
    _write(r, "app/events.py", "class Producer:\n    def produce(self, topic, value=None):\n        return None\n")
    _write(r, "app/views.py", "import confluent_kafka\nimport kombu\n"
           "from confluent_kafka import Producer\nfrom kafka import KafkaConsumer, KafkaProducer\n"
           "from .events import Producer as LocalProducer\n"
           "def inline(request, user):\n"
           "    KafkaProducer(bootstrap_servers='b:9092').send('signups', value=user.email.encode())\n"
           "def var(request, user):\n    p = KafkaProducer()\n    p.send(topic='orders', value=user.email)\n    p.flush()\n"
           "def confluent(request):\n    p = Producer({})\n    p.produce('signups', value=b'x')\n    p.poll(0)\n"
           "def module(request):\n    confluent_kafka.Producer({}).produce('signups')\n"
           "def local(request):\n    LocalProducer().produce('signups')\n"
           "def other(request):\n    kombu.Producer(None).produce('signups')\n"
           "def consume(request):\n    c = KafkaConsumer('signups')\n    c.poll()\n")
    names = ("inline", "var", "confluent", "module", "local", "other", "consume")
    _write(r, "app/urls.py", "from django.urls import path\nfrom . import views\nurlpatterns = [\n"
           + "".join(f"    path('{n}/', views.{n}),\n" for n in names) + "]\n")
    eps = {e.route: e for e in analyze_repo(str(r))}
    ext = {n: [x.split(" @ ")[0] for x in eps[f"{n}/"].e4_external.items] for n in names}
    assert ext == {"inline": ["kafka.send -> signups"], "var": ["kafka.send -> orders"],
                   "confluent": ["confluent_kafka.produce -> signups"],
                   "module": ["confluent_kafka.produce -> signups"], "local": [], "other": [], "consume": []}
    # the personal data is reported as leaving
    assert any(x.startswith("email → kafka.send") for x in eps["var/"].e6_pii.items), eps["var/"].e6_pii.items
