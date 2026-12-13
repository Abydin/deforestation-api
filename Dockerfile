# Deforestation check API, host-agnostic container: Hugging Face Spaces (Docker), Fly, or a home machine behind a tunnel.
# rasterio and shapely ship manylinux wheels that bundle GDAL and GEOS, so no apt packages are needed.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

# UID 1000 is what Hugging Face Spaces runs containers as; any host is fine with it.
RUN useradd --create-home --uid 1000 app
WORKDIR /app

COPY requirements-docker.txt .
RUN pip install -r requirements-docker.txt

COPY --chown=app:app app ./app
COPY --chown=app:app web ./web
# Empty, writable tile cache. Nothing is baked in: tiles are fetched on first use and lost with the container.
RUN mkdir -p /app/data/hansen && chown -R app:app /app/data

USER app

# A container is a deployment, so it starts in public mode (licence-unresolved layers off, no street basemap, tighter limits).
# Run with -e PUBLIC_MODE=false for a private copy. Secrets are never set here; pass FIRMS_MAP_KEY etc. at run time.
ENV PUBLIC_MODE=true PORT=7860 HANSEN_CACHE=/app/data/hansen
EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT','7860'), timeout=4).status == 200 else 1)"

# One worker on purpose: the rate limiter and concurrency cap are in memory, per process.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-7860}"]
