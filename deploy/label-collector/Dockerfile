# Optional container image for the label-return collector. Docker is not required to run it.
# Not built or verified here: Docker is not installed on the development computer.
# Build from the repository root: docker build -f deploy/label-collector/Dockerfile -t jev-label-collector .
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    JEV_COLLECTOR_HOST=0.0.0.0 \
    JEV_COLLECTOR_PORT=8765 \
    JEV_COLLECTOR_STORE=/data

WORKDIR /srv/jev
# The collector uses only the Python standard library; jev/__init__ imports stay stdlib-only.
COPY jev ./jev

RUN useradd --create-home --uid 10002 collector && mkdir -p /data && chown collector /data
USER collector
VOLUME ["/data"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD python -c "import os,urllib.request,sys; p=os.environ.get('JEV_COLLECTOR_PORT') or os.environ.get('PORT') or '8765'; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/health' % p, timeout=3).status == 200 else 1)"

# Secrets come from runtime env only: JEV_COLLECTOR_INGEST_TOKEN is required (the container refuses
# to start without it, and refuses replace-with placeholders); JEV_COLLECTOR_ADMIN_TOKEN is optional.
CMD ["python", "-m", "jev", "label-collector"]
