# What Lenscheck sees, what it doesn't, and how accurate it is

Lenscheck is deterministic static analysis: it parses your code and never runs it. When it can't tell,
it says so (⚠ potential, ? unknown, or an unresolved `<instance>` write) instead of guessing. Unknown is
never shown as safe.

## What it sees

| Edge | Covered |
|---|---|
| **Routes** | Django `urls.py` (`path`, `re_path`, `url`) with `include()` chains and regex fragments; views wrapped in the URLconf (`login_required(view)`, `cache_page(60)(View.as_view())`), the wrapper read like a decorator; function views and class views (`View`, DRF `APIView` / ViewSets, per-method handlers); Flask `@app.route` / blueprints; FastAPI `@app.get` / routers with prefixes |
| **Background jobs** | Celery `@shared_task` / `@task` / `@periodic_task`, management command `handle()`, signal receivers (`@receiver`, `post_save.connect`), Celery signal handlers (`@app.on_after_finalize.connect`, `@beat_init.connect`, `@worker_ready.connect`, …) — each analyzed like an endpoint |
| **DB reads / writes** | Django ORM managers and querysets (`get`, `filter`, `values`, `create`, `update`, `save`, `delete`, `bulk_*`, `get_or_create`, …); `filter().update()` counted as one write; FK traversal through `field__related` (not through lookups like `__in`); reverse-FK managers (`check.flip_set`); many-to-many writes to the join table (Django's default `<table>_<field>` or the `through=` model), from either side; methods called on a fetched model instance (`check = Check.objects.get(...); check.create_flip()`), through an FK field (`check.project.update_next_nag_dates()`), through a typed request attribute (`request.project.…`, declared as `project: Project` on the request class) and through a `@property` annotated `-> Model` (`self.owner_profile.…`); reading a `@property` runs its body; reverse accessors by `related_name` (`user.credentials`) and the reverse OneToOne accessor (`user.profile`); `annotate(Count("rel"))` reading the related table; `serializer.save()` / `form.save()` → their `Meta.model`; a generic view's own `create()` / `update()` / `form_valid()` (no generic save when it neither calls `super()` nor saves), also under a `post()` that calls `super().post()`; a built form's `__init__` (the field querysets and choices it sets); `get_object_or_404` (on a model or a bare manager, `get_object_or_404(File.objects, …)`); queryset builders (`using`, `select_related`, …) take the read or write of the call that ends the chain; custom manager methods; a model's other managers (`Topic.active.filter()`, `published = TopicQuerySet.as_manager()`, one declared on an abstract base); raw SQL (`cursor.execute`, `.raw()`) table names; SQLAlchemy models via `__tablename__`; SQLAlchemy 2 statements (`select` / `insert` / `update` / `delete`, chained or kept in a variable) run by `execute`, `scalars`, `scalar`, `paginate`, `first_or_404`; `session.get(Model, pk)`; `session.add(Model(…))` |
| **External calls** | any call on `requests`, `httpx`, `aiohttp`, `urllib`, `stripe`, `razorpay`, `boto3`, `sendgrid`, `smtplib`; repo subclasses of a `requests` / `httpx` / `aiohttp` / `urllib3` client, built directly, returned by a function annotated `-> ThatClass`, or passed as a parameter annotated with it (HTTP verbs only); the destination host / path when it's a literal, f-string or resolvable settings constant; the HTTP verb |
| **Async** | Celery `.delay()` / `.apply_async()` / `send_task('name')`, `sender.add_periodic_task(…, task.s())`, `threading.Thread(target=…)`. What an enqueued repo task writes ranks the endpoint (an open endpoint that starts a writing task is 🔴), one hop deep, without becoming the endpoint's own DB facts |
| **Cache** | Django cache reads vs writes / invalidations |
| **Auth** | DRF `permission_classes` / `authentication_classes` (including module constants and `DEFAULT_PERMISSION_CLASSES`), Flask auth decorators (`login_required`, `jwt_required`, …), FastAPI `Depends` / `Security`; Django 5.1's `LoginRequiredMiddleware`: always added in settings → login by default and `@login_not_required` views public; added under an `if` → unknown, with the condition. A repo permission class whose `has_permission()` only compares a header / query / cookie with a key and never reads the user is an **app key, not a login**: an endpoint guarded only by such classes is "verify" (with `IsAuthenticated` it stays a login) |
| **PII** | sensitive fields (email, phone, password, address, date of birth, card, national IDs, …), also as ORM column names in `.values()` / `.values_list()` / `.only()`, traced to where they go: an external API, a log or a task queue (✓ leaves the system) or back to the client (⚠). A one-time code (`otp`) returned in a response is a separate 🔴 fact; sending it by SMS or mail is not |
| **Call following** | helpers in your repo: `self.`/`cls.` methods, `Class.method()`, service objects kept on `self` (`self.dao = Dao()` in `__init__`, a module-level instance), the target of an in-process `threading.Thread(target=…)` or `transaction.on_commit(fn)`, module functions, sibling-module imports (a bare `list()` / `Exception()` is the builtin unless the module defines or imports that name, and a name imported from a library is the library's; `typing.overload` stubs are skipped for the real definition; `from pkg.sub import mod` resolves from the repo root, else to the one repo file ending in `pkg/sub/mod.py`). What a helper returns comes from its `-> Model` / `-> Model | None` / `-> QuerySet[Model]` / `-> tuple[Model, bool]` annotation, else from its `return` statements (including tuple-unpacking `check, rw = helper(...)`). `form.is_valid()` runs the form's `clean()` / `clean_<field>()` (and a serializer's `validate*`). Depth adapts: a branch stops after 3 hops that add nothing new (hard cap 8, 250 functions per endpoint) |

## What it doesn't see (yet)

Measured on real code (see below), these are the biggest gaps, most common first:

1. **Helpers it can't type**: a helper with no return annotation whose `return` is opaque (a registry lookup, a
   dict, a dynamically built object). Its result's methods aren't followed, and a `save()` on it is recorded as
   an unresolved `<instance>` write (flagged, but without the table name).
2. **Work your code triggers implicitly**: signal handlers fired by an ORM write, middleware, `save()` / `delete()`
   overrides reached through a model manager, and `ForeignKey(settings.AUTH_USER_MODEL)` relations (the target
   isn't resolved, so reverse accessors on the user model aren't linked to them).
3. **Foreign-key dereferences**: `check.project` fetches the project (a lazy query, or a join if you
   `select_related`), but a plain dereference isn't recorded as a read. Calling a method on it is followed.
4. **Dynamic dispatch**: `getattr(obj, name)()`, handlers chosen at runtime, plugin registries,
   dependency-injection containers.
5. **Runtime-built queries**: raw SQL whose table name comes from a variable; a model passed in from a
   call site it can't resolve.
6. **Outside the known lists**: HTTP or SDK clients other than the ones above (e.g. a Twilio or Kafka
   client), network calls made through `subprocess`.
7. **Column level**: access is tracked per table, not per column. Read vs write labels aren't scored below:
   a `channel_q = Channel.objects.filter(...)` later `.update()`-d is labelled a read and a write.
8. **Installed packages**: only your repo's code is analyzed. Dependency bumps are scanned separately
   (`scan_deps`).
9. **Who holds a key**: an app-key permission class is shown as "verify"; whether the key ships in a browser or
   stays on a server is not in the code. A signature or token checked inside the handler (a signed webhook, a
   secret in the URL) is not read: such an endpoint shows as open.

**One walk, several frontends.** The call walk and the scoring are shared and know no language
(`lenscheck/engine/walk.py`, fed one frame per function by a frontend; see
[the Step 0 design](docs/design/step-0-function-ir.md)). These features still read the Python frontend's own
internals, so they work on Python code only: flow and trace, the guard check, the dependency scan, table names in
provenance, the map's file list, the cross-repo index, and the review's list of files it could not parse.

## How accurate is it?

### 1. Labelled fixture corpus (regression suite)

57 endpoints across Django + DRF, Flask and FastAPI with Django ORM and SQLAlchemy, including deliberate
traps ([lenscheck-extractor-tests](https://github.com/AnkushSinghGandhi/lenscheck-extractor-tests),
`megashop` + `torture`). Ground truth was written by hand from what each endpoint does.

| Edge | Result |
|---|---|
| Routes found | 57 / 57 |
| DB tables | 72 / 72 found, 0 invented (precision 100%, recall 100%) |
| External calls | 11 / 11 |
| Async dispatch | 7 / 7 |
| Cache | 7 / 7 |
| Auth (open / closed / unknown) | 29 / 29 |
| PII | 16 / 16 |

**Read this with care:** the fixtures were written by the same author as the tool, and every miss they
ever exposed was fixed. They prove it doesn't regress on known patterns; they don't predict accuracy on
your code. That's what the next check is for.

### 2. Real-world spot check

[healthchecks](https://github.com/healthchecks/healthchecks) at `ab4b5c4` (2026-11-01), a public Django
app. 15 HTTP endpoints with DB facts, picked at random, checked by hand against the code (following
helpers, model methods, properties and form code). Table level, like the fixtures.

| | Count |
|---|---|
| Tables the endpoints really touch | 57 |
| Named correctly | 55 (96%) |
| Named wrongly (invented) | **0** |
| Missed | 2, both in one endpoint: reverse accessors (`user.credentials` by `related_name`, `user.profile` OneToOne) |
| Endpoint resolved to the wrong handler | 0 |

Four of the 15 are near-identical "add an integration" views. Without them: 37 tables, 35 named correctly
(95%), still 0 invented.

**These numbers are from before the two misses were fixed:** the sample was drawn, scored by hand, and only
then were the misses fixed (reverse accessors now resolve, and re-running the endpoint finds all four of its
tables). The fix isn't counted in the score.

**How the sample was kept honest, and where it stops:** this is the sixth random sample from this one repo.
The first five (75 endpoints) were used to find and fix bugs: a URL resolving to a same-named model method;
reverse-FK managers; methods on fetched instances, FK fields, request attributes and properties; many-to-many
join tables; default table names; helper return annotations and tuple returns; form validation; aggregate
joins. Each fix has a regression test that fails without it. This sample excludes every endpoint seen before
and was drawn from the 38 that were left, so it is smaller and more homogeneous than the first. After 75
endpoints of tuning on one codebase, expect the numbers to be **optimistic for yours**: a second, unrelated
repo is the check that would show by how much.

### 3. Open-source apps it is measured on

Twenty-four public apps, none written by the author: 15 Django, 5 Flask and 4 FastAPI. They were measured in
rounds, and each round used apps the engine had never been tuned on:

1. Endpoints are sampled at random (seeded). What each one really does (its route, its auth, the tables it reads
   and writes, its outside calls) is labelled by hand from the code, before looking at Lenscheck's answer.
2. Lenscheck's answers are scored against the labels. The misses are fixed afterwards, each with a test that fails
   without the fix, so a fix never improves the round's own score.
3. From then on those apps are "seen" (later fixes are tuned on them), so the next round uses fresh ones.

Round 5 checks pull requests instead of endpoints: `lenscheck review` on real commits of the round 4 apps, each
commit against its parent, compared with what the diff really changes.

Every engine change is also run on all of them before and after (the no-harm check): a change may add facts, each
one explained, but never lose a fact the engine found before.

| Round | App | Framework | Commit measured |
|---|---|---|---|
| 1 | [netbox](https://github.com/netbox-community/netbox) | Django | [`df61b18`](https://github.com/netbox-community/netbox/commit/df61b18) (2026-12-14) |
| 1 | [pretix](https://github.com/pretix/pretix) | Django | [`2853f8c`](https://github.com/pretix/pretix/commit/2853f8c) (2026-12-14) |
| 1 | [taiga-back](https://github.com/taigaio/taiga-back) | Django | [`ac6755f`](https://github.com/taigaio/taiga-back/commit/ac6755f) (2026-12-02) |
| 1 | [mezzanine](https://github.com/stephenmcd/mezzanine) | Django | [`85dfd41`](https://github.com/stephenmcd/mezzanine/commit/85dfd41) (2026-04-19) |
| 1 | [redash](https://github.com/getredash/redash) | Flask | [`4b6a2fa`](https://github.com/getredash/redash/commit/4b6a2fa) (2026-12-01) |
| 1 | [flask-realworld-example-app](https://github.com/gothinkster/flask-realworld-example-app) | Flask | [`4b95fb2`](https://github.com/gothinkster/flask-realworld-example-app/commit/4b95fb2) (2019-09-01) |
| 1 | [full-stack-fastapi-template](https://github.com/fastapi/full-stack-fastapi-template) | FastAPI | [`a79cf1c`](https://github.com/fastapi/full-stack-fastapi-template/commit/a79cf1c) (2026-12-05) |
| 1 | [fastapi-realworld-example-app](https://github.com/nsidnev/fastapi-realworld-example-app) | FastAPI | [`029eb77`](https://github.com/nsidnev/fastapi-realworld-example-app/commit/029eb77) (2022-08-21) |
| 2 | [authentik](https://github.com/goauthentik/authentik) | Django | [`e9104cf`](https://github.com/goauthentik/authentik/commit/e9104cf) (2026-12-14) |
| 2 | [pretalx](https://github.com/pretalx/pretalx) | Django | [`9f000f0`](https://github.com/pretalx/pretalx/commit/9f000f0) (2026-12-15) |
| 2 | [django-helpdesk](https://github.com/django-helpdesk/django-helpdesk) | Django | [`d823f71`](https://github.com/django-helpdesk/django-helpdesk/commit/d823f71) (2026-12-08) |
| 2 | [CTFd](https://github.com/CTFd/CTFd) | Flask | [`0cead44`](https://github.com/CTFd/CTFd/commit/0cead44) (2026-12-14) |
| 2 | [lemur](https://github.com/Netflix/lemur) | Flask | [`3a3c2c2`](https://github.com/Netflix/lemur/commit/3a3c2c2) (2026-07-06) |
| 2 | [microblog](https://github.com/miguelgrinberg/microblog) | Flask | [`a975ef6`](https://github.com/miguelgrinberg/microblog/commit/a975ef6) (2025-04-06) |
| 2 | [polar](https://github.com/polarsource/polar) | FastAPI | [`68b46be`](https://github.com/polarsource/polar/commit/68b46be) (2026-12-14) |
| 2 | [dispatch](https://github.com/Netflix/dispatch) | FastAPI | [`dd2837e`](https://github.com/Netflix/dispatch/commit/dd2837e) (2025-09-02) |
| 3 | [InvenTree](https://github.com/inventree/InvenTree) | Django | [`dacd373`](https://github.com/inventree/InvenTree/commit/dacd373) (2026-12-15) |
| 3 | [awx](https://github.com/ansible/awx) | Django | [`789be8f`](https://github.com/ansible/awx/commit/789be8f) (2026-12-14) |
| 3 | [paperless-ngx](https://github.com/paperless-ngx/paperless-ngx) | Django | [`14fd01c`](https://github.com/paperless-ngx/paperless-ngx/commit/14fd01c) (2026-12-15) |
| 3 | [zulip](https://github.com/zulip/zulip) | Django | [`b78dd34`](https://github.com/zulip/zulip/commit/b78dd34) (2026-12-14) |
| 4, 5 | [addons-server](https://github.com/mozilla/addons-server) | Django | [`9f7eac5`](https://github.com/mozilla/addons-server/commit/9f7eac5) (2026-12-14) |
| 4, 5 | [kitsune](https://github.com/mozilla/kitsune) | Django | [`4956596a`](https://github.com/mozilla/kitsune/commit/4956596a) (2026-12-14) |
| 4, 5 | [readthedocs.org](https://github.com/readthedocs/readthedocs.org) | Django | [`340f75d`](https://github.com/readthedocs/readthedocs.org/commit/340f75d) (2026-12-14) |
| 4, 5 | [weblate](https://github.com/WeblateOrg/weblate) | Django | [`f4e7c02`](https://github.com/WeblateOrg/weblate/commit/f4e7c02) (2026-12-15) |

**What this means for you:** when Lenscheck names a table, it's right. Treat ⚠ and `<instance>` as "look
here", and expect misses where a helper's result can't be typed or effects hide in signals and middleware.

Issues with a small example of a miss are the fastest way to close the gaps above.

## Reading the markers

| Marker | Means |
|---|---|
| ✓ | verified: resolved directly in the code |
| ⚠ | potential: found through a helper, a heuristic, or with part of it unresolved — look at it |
| ? | unknown: Lenscheck couldn't tell (e.g. no auth marker it recognizes) |
| `<instance>` | a write whose table it couldn't name |
| n/a | nothing of that kind found |
