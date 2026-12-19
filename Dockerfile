# Deforestation check API, host-agnostic container: Hugging Face Spaces (Docker), Fly, or a home machine behind a tunnel.
# rasterio and shapely ship manylinux wheels that bundle GDAL and GEOS. The one system library they do not bundle is libexpat1,
# which the slim base lacks (found by running a real check in the built image on 2026-12-13).
# Pinned to a patch tag AND its digest (the multi-arch index, resolved from the Docker Hub registry API on 2026-12-13), so a rebuild
# gets the same base. To update: look up the digest of the new tag in the registry, change both, rebuild, run the tests.
FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update && apt-get install -y --no-install-recommends libexpat1 && rm -rf /var/lib/apt/lists/*

# UID 1000 is what Hugging Face Spaces runs containers as; any host is fine with it.
RUN useradd --create-home --uid 1000 app
WORKDIR /app

# Every dependency, direct and transitive, is pinned with hashes (requirements-docker.in is the source, see its header to regenerate).
COPY requirements-docker.txt .
RUN pip install --require-hashes --no-deps -r requirements-docker.txt

# The code is owned by root and read-only for the app user, which can write only the tile cache below.
COPY deforestation_engine ./deforestation_engine
COPY web ./web
# The AGPL-3.0 licence text and the data attributions ship with the image.
COPY LICENSE DATA-LICENCES.md ./
# Empty, writable tile cache. Nothing is baked in: tiles are fetched on first use and lost with the container.
RUN mkdir -p /app/data/hansen && chown -R app:app /app/data

USER app

# A container is a deployment, so it starts in public mode (licence-unresolved layers off, no street basemap, tighter limits).
# Run with -e PUBLIC_MODE=false for a private copy. Secrets are never set here; pass FIRMS_MAP_KEY etc. at run time.
ENV PUBLIC_MODE=true PORT=7860 HANSEN_CACHE=/app/data/hansen WEB_DIR=/app/web
EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT','7860'), timeout=4).status == 200 else 1)"

# One worker on purpose: the rate limiter and concurrency cap are in memory, per process.
CMD ["sh", "-c", "exec uvicorn deforestation_engine.main:app --host 0.0.0.0 --port ${PORT:-7860}"]
