# Lenscheck rules

Every finding Lenscheck reports belongs to one of the rules below. The PR comment links here.

Two kinds of rules:

- **Semantic changes** (`lenscheck/<kind>`) describe what a PR changes in an endpoint's behavior. They
  are review signals, not weaknesses: a new endpoint is not a bug. Their severity comes from the facts
  (an unauthenticated write is 🔴, a renamed handler is 🟢).
- **Invariants** (`lenscheck/invariant/<id>`) are properties your codebase has kept, mined from its
  history and confirmed by you. Breaking one is a weakness, so the security ones carry a CWE and an
  OWASP Top 10:2021 category.

| Rule | Weakness | OWASP Top 10:2021 |
|---|---|---|
| `lenscheck/invariant/auth-before-write` | CWE-306 Missing Authentication for Critical Function | A07 Identification and Authentication Failures |
| `lenscheck/invariant/pii-egress-authed` | CWE-359 Exposure of Private Personal Information to an Unauthorized Actor | A01 Broken Access Control |
| `lenscheck/invariant/external-egress-allowlist` | CWE-201 Insertion of Sensitive Information Into Sent Data | A01 Broken Access Control |

An invariant finding's **status** (in the message) tells you where it
came from: `NEW VIOLATION` (this PR added it), `WEAKENING` (this PR widens what counts as acceptable),
`STILL-VIOLATING` / `STILL-OUT` (it was already there), `RESOLVED` (a baselined exception is gone).
The status is not part of the identity: when a NEW VIOLATION is merged and becomes STILL-VIOLATING it
stays the same alert (fingerprint `inv::<id>::<route>`).

**Modes.** A mode changes two things only: how a finding is ranked when Lenscheck could not see a login check,
and how much the PR comment shows. A confirmed 🔴 (an endpoint confirmed open that writes or exposes personal
data, or personal data leaving the app) is 🔴 in every mode, and no mode drops a 🔴 or 🟠.

| Mode | A finding whose login Lenscheck could not see (write or personal data) | The PR comment |
|---|---|---|
| `strict` | 🔴 | lists every item |
| `balanced` (default) | 🟠 "verify it needs a login" | up to 10 items to check |
| `quiet` | 🟠 "verify it needs a login" | only 🔴/🟠; the "verify" ones are folded, 🟡/🟢 are counted and stay in the full report |

---

## Semantic changes

### new-endpoint

**What:** a route, management command, Celery task or signal handler that did not exist on the base branch.

**Why it matters:** a new entrypoint is new attack surface and new data access. 🔴 when it writes to the
database or touches personal data and is confirmed open (`AllowAny`, `@login_not_required`, a public route). 🟠
instead when its login is unknown: no login check was found (one may sit in a URL wrapper, middleware or a custom
decorator Lenscheck doesn't read) or the login default could not be read (login middleware added under an `if`, DRF
settings built at runtime, a permission constant it could not resolve): verify it needs a login.

**How to fix:** check the auth decorator/permission class is there, and that what it writes and sends
(the `investigate` lines) is what the PR meant to add.

### changed

**What:** an existing entrypoint gained or lost behavior: an auth change, a DB read/write, an external
call, personal data, async dispatch or cache use.

**Why it matters:** the same URL now does more, or less. 🔴 when auth got weaker or an endpoint confirmed open
starts writing or handling personal data; 🟠 for a new external call on a money path, or a new write where the login
is unknown. What lenscheck no longer sees it do ("no longer seen writing …",
"no longer seen calling …") is listed as 🟢, not as a thing to check: it was removed, or moved somewhere lenscheck
can't follow (a new helper), so read it as a hint, not a fact.

**How to fix:** read the `why` line; each new fact has a file:line. If the new behavior is intended,
nothing to do. If auth was weakened by accident, restore it.

### removed-endpoint

**What:** an entrypoint that existed on the base branch is gone (no longer routed, or the command/task
is no longer defined).

**Why it matters:** clients, cron jobs or other services may still call it, and the rows it used to
write may now go stale.

**How to fix:** confirm nothing calls it (`lenscheck crossrepo` lists cross-service callers) and that
its data has a new owner.

### refactor

**What:** the handler was renamed or moved, and every fact (auth, tables, calls) is unchanged.

**Why it matters:** it usually doesn't; it's listed so reviewers can skip it with confidence.

**How to fix:** nothing.

---

## Invariants

### auth-before-write

**Rule:** every endpoint that writes to the database is authenticated.

**Why it matters:** an unauthenticated write lets anyone create or change data. CWE-306, OWASP A07:2021.

**How to fix:** add authentication (a login decorator, an authenticated permission class) to the
endpoint. If the endpoint must be public (a signup form, a webhook), verify the caller another way
(a signature, a captcha) and [accept the finding](#accepting-a-finding) with that reason.

### pii-egress-authed

**Rule:** HTTP endpoints that handle personal data (and so can send it out in a response or a call)
are authenticated.

**Why it matters:** personal data reachable without login is a privacy breach. CWE-359, OWASP A01:2021.

**How to fix:** require authentication and check the caller may see that person's data, or stop
returning/sending the personal fields.

### external-egress-allowlist

**Rule:** external and personal-data egress goes only to the destinations you approved when you
confirmed the invariant.

**Why it matters:** a new destination is a new place your users' data can end up. CWE-201, OWASP A01:2021.
A `WEAKENING` (a new destination in this PR) is shown above everything else on purpose.

**How to fix:** if the destination is intended, add it to the invariant's approved list in a reviewed
change; otherwise remove the call.

### auth-group

**Rule:** mined invariants named `auth-group:<prefix>`: every HTTP endpoint under that URL prefix (a
group of 4 or more) is authenticated, as it has been in the repo's history.

**Why it matters:** one open endpoint in an otherwise authenticated area is usually an oversight.

**How to fix:** add the authentication the rest of the group uses, or
[accept the finding](#accepting-a-finding) with a reason.

---

## Other checks

### intent-contradiction

**What:** the PR's title or description claims something its code doesn't do, for example
"refactor: no behavior change" while an endpoint gains a DB write.

**Why it matters:** reviewers read the description first and skim the rest.

**How to fix:** fix the description, or split the behavior change into its own PR.

### guard-weakened

**What:** the condition protecting a sensitive step (a DB write, an external call, a task dispatch) was
loosened between the base and the PR. Three shapes: **removed** (the guard is gone), **widened** (it admits
more than before — `status == "paid"` → `status in ("paid", "refunded")`, an `and` conjunct dropped, `>` → `>=`,
or reduced to `if True`), and **changed** (swapped for a different condition, direction unknown).

**Why it matters:** these are the bugs a line-by-line scanner and a plain diff both miss, because the facts
(which table, what auth) don't change — only the condition does. A loosened refund guard lets an
already-refunded order be refunded again; a dropped `is_staff` conjunct lets non-admins through.

**Advisory:** a guard change is a thing to *check*, not a proven bug, so it never blocks a merge. 🟠 for a
removed or widened guard on a write/external call, 🟡 for a swap. A guard that got *stricter* is not flagged.

**How to fix:** confirm the new condition is intended. If it's a bug, restore the check. If it's intended,
nothing to record — this is advisory and doesn't gate.

### dependency-capability

**What:** a bumped dependency can now do something the old version couldn't: network calls, spawning
processes, native code, dynamic exec, writing files, reading the environment. ⚠ when a version couldn't
be fetched or parsed (never reported as safe).

**Why it matters:** a library update is code you didn't review, with your app's permissions.

**How to fix:** read the new version's changelog for the gained capability; pin the old version if
it's unexpected.

---

## Using these with other tools

- **GitHub code scanning, SonarQube:** run them next to Lenscheck on the same PR. They check code line by
  line; Lenscheck checks what a change does to each endpoint. The security rules carry their CWE and OWASP
  category (above), so a finding maps to the same standard.

## Accepting a finding

When an invariant violation is intended (a public signup form, a signed webhook) or wrong, accept it instead
of living with a red check. From the dashboard: Invariants → click a `viol:N` cell → **Accept** on the route,
with a reason (required) and, optionally, an "accepted until" date. It lands in the policy file's `accepted`
list (a pull request for a GitHub rules file):

```json
"accepted": [{"repo": "acme/shop", "rule": "auth-before-write", "route": "api/signup/",
              "reason": "public signup, rate-limited at the proxy", "by": "ana@acme.dev",
              "at": "2026-12-09", "until": "2027-03-31"}]
```

- An accepted finding doesn't count as a violation and doesn't block (`--fail-on violation`); `--fail-on crit`
  still blocks a PR's own 🔴 changes. It stays visible as `✅ ACCEPTED` with its reason in the PR comment and
  on the dashboard, and the dashboard's open-write count drops.
- After `until` it counts again on its own. **Revoke** (Invariants or Settings → Accepted findings) removes it.
- Lead, security and admin may accept. The server records who and when (`by`, `at`); the page can't set them.
