# shop-demo — the purpose-built hero demo

A tiny Django REST app whose PR #128 ("add customer analytics + export") sneaks in **three red flags**:
auth weakened (`IsAuthenticated → AllowAny`), a new public endpoint exposing PII, and a new external
call to an analytics vendor with PII (email) egress. It reviews to the ideal money-shot.

Re-bake (the same for `insta-demo.patch` → `insta-growth-212.json`, labelled `#212 add discovery, ads, billing & growth`):

```bash
git init -q /tmp/shop && git -C /tmp/shop am -q "$PWD/demo/src/shop-demo.patch"    # its two commits, as text
BASE=$(git -C /tmp/shop rev-list --max-parents=0 HEAD) HEAD=$(git -C /tmp/shop rev-parse HEAD)
lenscheck review /tmp/shop --base "$BASE" --head "$HEAD" --json /tmp/shop.json    # no --pr: that fetches a real PR
python3 - <<'PY'
import json
r = json.load(open("/tmp/shop.json"))
r.update(title=r["summary"], base="main", head="#128 add customer analytics + export")   # label it as the PR
json.dump(r, open("demo/shop-scary-128.json", "w"), ensure_ascii=False, indent=2)
PY
```
