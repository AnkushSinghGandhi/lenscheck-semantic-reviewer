# Lenscheck

Semantic PR review for web backends; today Python (Django, DRF, Flask, FastAPI). For every endpoint a change touches it says what
changed: **auth**, **tables read and written**, **outside calls**, **PII**. It reads the code (AST), so a review needs no
network and no LLM. The image runs the **team dashboard** by default and also has the whole CLI.

Source, docs and issues: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer · License: Apache-2.0

## Quick start

Map every endpoint of a repo, worst first (nothing to install, nothing leaves your machine):

```bash
docker run --rm -v "$PWD:/repo" ankushsinghgandhi/lenscheck lenscheck map /repo
```

Run the team dashboard (it refuses to listen on `0.0.0.0` without a token or an SSO proxy in front):

```bash
docker volume create lenscheck-data
docker run -d --name lenscheck -p 8765:8765 -v lenscheck-data:/data \
  -e LENSCHECK_TOKEN="$(openssl rand -hex 16)" ankushsinghgandhi/lenscheck
```

The worker that clones repos and refreshes the dashboard runs from the same image and volume:

```bash
docker run -d --name lenscheck-worker -v lenscheck-data:/data -e GITHUB_TOKEN \
  ankushsinghgandhi/lenscheck lenscheck dashboard worker --clone-dir /data/repos --out /data/dashboard
```

Open http://localhost:8765 and log in with the token. Behind an SSO proxy (oauth2-proxy) set
`LENSCHECK_TRUST_PROXY=1` instead of a token and publish the port only to the proxy.

## Tags

| Tag | Meaning |
|---|---|
| `latest` | the newest release |
| `5`, `5.1` | the newest release of that major or minor |
| `5.1.1` | one exact release: pin this one in production |

Platforms: `linux/amd64`, `linux/arm64`. The same image is on `ghcr.io/ankushsinghgandhi/lenscheck`.

## What is inside

- Debian stable (slim) with the release **.deb** of Lenscheck, the same file as on the release page, plus `git` and `gh`
- runs as a non-root user (uid 1000); everything it keeps is in the `/data` volume
- port `8765`; `LENSCHECK_DASHBOARD_DIR=/data/dashboard`, `LENSCHECK_CLONE_DIR=/data/repos`

## Other ways to run Lenscheck

- GitHub Action (review every PR): `uses: AnkushSinghGandhi/lenscheck-semantic-reviewer@v5`
- `pip install lenscheck-semantic-reviewer`, or the `.deb` / `.rpm` from the [releases](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/releases)

Full guide: [DASHBOARD.md](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/blob/main/guides/DASHBOARD.md#running-it-in-docker).
