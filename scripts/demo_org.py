#!/usr/bin/env python3
"""A public demo org for the docs' screenshots: shop + insta (scripts/demo-patches bundles) and billing (tests/fixtures/blog),
replayed as backdated commits so the dashboard's trend has a history. No company code anywhere.

    python3 scripts/demo_org.py <work dir>       # makes <work dir>/acme/{shop,insta,billing}
"""
import datetime
import os
import shutil
import subprocess
import sys

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))      # the repo root
NOW = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)


def run(*a, cwd=None, env=None):
    return subprocess.run(a, cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout


def commit(repo, msg, days):
    when = (NOW - datetime.timedelta(days=days)).isoformat()
    env = dict(os.environ, GIT_AUTHOR_NAME="Acme Dev", GIT_AUTHOR_EMAIL="dev@acme.example",
               GIT_COMMITTER_NAME="Acme Dev", GIT_COMMITTER_EMAIL="dev@acme.example",
               GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
    run("git", "add", "-A", cwd=repo)
    run("git", "commit", "-qm", msg, cwd=repo, env=env)


def tree(src, rev, repo):
    """Replace the work tree (all but .git) with `rev` of `src`."""
    for name in os.listdir(repo):
        if name != ".git":
            p = os.path.join(repo, name)
            shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
    archive = subprocess.run(["git", "-C", src, "archive", rev], check=True, capture_output=True).stdout
    subprocess.run(["tar", "-x", "-C", repo], input=archive, check=True)


def rules(work, repo, days, gate=True):
    """Confirm the org baseline's rules as they stand now (today's breaks become known exceptions), and add the
    review workflow as `lenscheck init` writes it (gating on a broken rule, or comments only)."""
    os.makedirs(os.path.join(repo, ".lenscheck"), exist_ok=True)
    env = dict(os.environ, PYTHONPATH=SRC)
    run(sys.executable, "-m", "lenscheck", "invariants", repo, "--bootstrap", "--baseline",
        os.path.join(SRC, "org-baseline.sample.json"), "--out", os.path.join(repo, ".lenscheck", "invariants.json"),
        cwd=os.path.join(work, "invwork"), env=env)
    run(sys.executable, "-m", "lenscheck", "init", *(["--gate"] if gate else []), cwd=repo, env=env)
    commit(repo, "confirm the team's rules and review every PR", days)


def init(A, name):
    repo = os.path.join(A, name)
    os.makedirs(repo)
    run("git", "init", "-q", "-b", "main", cwd=repo)
    return repo


def build(work):
    """Make <work>/acme/{shop,insta,billing}; returns that acme folder."""
    A = os.path.join(work, "acme")
    shutil.rmtree(A, ignore_errors=True)
    os.makedirs(os.path.join(work, "invwork"), exist_ok=True)
    os.makedirs(A)
    for name in ("shop", "insta"):           # each demo app is a text patch series, so its source is reviewable
        src = os.path.join(A, ".src-" + name)
        run("git", "init", "-q", src)
        run("git", "-c", "user.name=demo", "-c", "user.email=demo@example.com", "am", "-q",
            os.path.join(SRC, "scripts", "demo-patches", name + "-demo.patch"), cwd=src)

    # shop: the orders API, rules confirmed, and PR #128 open on a branch (the Impact report's example)
    shop = init(A, "shop")
    tree(os.path.join(A, ".src-shop"), "HEAD~1", shop)
    commit(shop, "shop: orders API (authed, stripe payments)", 70)
    rules(work, shop, 66)
    run("git", "checkout", "-q", "-b", "feature/customer-analytics", cwd=shop)
    tree(os.path.join(A, ".src-shop"), "HEAD", shop)
    os.makedirs(os.path.join(shop, ".lenscheck"), exist_ok=True)
    run("git", "checkout", "main", "--", ".lenscheck", ".github", cwd=shop)
    commit(shop, "add customer analytics + export dashboard (#128)", 1)
    run("git", "checkout", "-q", "main", cwd=shop)

    # insta: the feed API, rules confirmed, then PR #212 merged three weeks ago (the trend's jump)
    insta = init(A, "insta")
    tree(os.path.join(A, ".src-insta"), "HEAD~1", insta)
    commit(insta, "instagram api: feed, posts, stories, follows, media (authed)", 63)
    rules(work, insta, 60, gate=False)
    tree(os.path.join(A, ".src-insta"), "HEAD", insta)
    os.makedirs(os.path.join(insta, ".lenscheck"), exist_ok=True)
    run("git", "checkout", "HEAD", "--", ".lenscheck", ".github", cwd=insta)
    commit(insta, "add discovery, ads, billing & growth (#212)", 20)

    # billing: the blog fixture, its routes added over the weeks
    billing = init(A, "billing")
    fx = os.path.join(SRC, "tests", "fixtures", "blog")
    for f in os.listdir(fx):
        if f != "urls.py":
            shutil.copy(os.path.join(fx, f), billing)
    routes = ['    path("api/orders", CreateOrder.as_view(), name="create-order"),',
              '    path("api/stats", PublicStats.as_view(), name="public-stats"),',
              '    path("api/open-write", OpenWrite.as_view(), name="open-write"),',
              '    path("api/checkout", Checkout.as_view(), name="checkout"),']
    head = 'from django.urls import path\nfrom .views import CreateOrder, PublicStats, OpenWrite, Checkout\n\nurlpatterns = [\n'
    for i, days in enumerate((56, 42, 28, 12)):
        open(os.path.join(billing, "urls.py"), "w").write(head + "\n".join(routes[:i + 1]) + "\n]\n")
        commit(billing, ["billing: create orders", "public order stats", "bulk order import", "checkout"][i], days)
        if i == 0:
            rules(work, billing, 50)

    for name in ("shop", "insta", "billing"):
        print(name, run("git", "log", "--all", "--format=%h %ad %s", "--date=short", cwd=os.path.join(A, name)).strip().replace("\n", " | "))
    return A


if __name__ == "__main__":
    build(os.path.abspath(sys.argv[1]))
