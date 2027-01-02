# The team dashboard as an image: ghcr.io/ankushsinghgandhi/lenscheck and ankushsinghgandhi/lenscheck on Docker Hub
# (built in .github/workflows/publish.yml). It installs the release .deb, the same file users download. To build it
# locally put the .deb in dist/ first: build it as in packaging/nfpm.yaml, or take it from the release page.
#   docker run -p 8765:8765 -e LENSCHECK_TOKEN=... -v lenscheck-data:/data ghcr.io/ankushsinghgandhi/lenscheck
# Run the worker from the same image: `... ghcr.io/ankushsinghgandhi/lenscheck lenscheck dashboard worker ...`
FROM debian:stable-slim@sha256:09afc6087a444deec19abd798c3329eb75ced50e45e37455e4fe638ef4bc84db

# the .deb brings python3, git and tar · gh: `lenscheck post` and the PR bot post through `gh api`
COPY dist/lenscheck_*_all.deb /tmp/
RUN apt-get update && apt-get install -y --no-install-recommends /tmp/lenscheck_*_all.deb gh ca-certificates openssl \
 && rm -rf /var/lib/apt/lists/* /tmp/*.deb \
 && git config --system --add safe.directory '*'      # a mounted repo is owned by another uid: read it anyway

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
