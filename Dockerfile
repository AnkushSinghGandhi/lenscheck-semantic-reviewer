# The team dashboard as an image: ghcr.io/ankushsinghgandhi/lenscheck (built in .github/workflows/publish.yml).
#   docker run -p 8765:8765 -e LENSCHECK_TOKEN=... -v lenscheck-data:/data ghcr.io/ankushsinghgandhi/lenscheck
# Run the worker from the same image: `... ghcr.io/ankushsinghgandhi/lenscheck lenscheck dashboard worker ...`
FROM python:3.12-slim

# git: clone and read the repos · gh: `lenscheck post` and the PR bot post through `gh api`
RUN apt-get update && apt-get install -y --no-install-recommends git gh ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && git config --system --add safe.directory '*'      # a mounted repo is owned by another uid: read it anyway

COPY pyproject.toml LICENSE NOTICE PYPI_README.md /tmp/src/
COPY lenscheck /tmp/src/lenscheck
RUN pip install --no-cache-dir /tmp/src && rm -rf /tmp/src

RUN useradd -m -u 1000 lenscheck && mkdir -p /data && chown lenscheck /data
USER lenscheck
WORKDIR /data

# 0.0.0.0 so the published port reaches it; with no LENSCHECK_TOKEN and no SSO proxy (LENSCHECK_TRUST_PROXY=1) the
# server refuses to start, the same rule as everywhere else
ENV HOST=0.0.0.0 PORT=8765 PYTHONUNBUFFERED=1 \
    LENSCHECK_DASHBOARD_DIR=/data/dashboard LENSCHECK_CLONE_DIR=/data/repos
EXPOSE 8765
VOLUME /data
CMD ["lenscheck", "dashboard", "serve", "--no-open"]
