FROM python:3.12-slim-bookworm
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp/home
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 && rm -rf /var/lib/apt/lists/*
RUN python -m pip install --no-cache-dir 'playwright==1.66.0' 'aiohttp>=3.11,<4'
RUN python -m playwright install --with-deps chromium && chmod -R a+rX /ms-playwright && rm -rf /var/lib/apt/lists/*
ARG VIEWER_UID=1000
ARG VIEWER_GID=1000
RUN (getent group "$VIEWER_GID" >/dev/null || groupadd --gid "$VIEWER_GID" spiderpics-viewer) \
 && (getent passwd "$VIEWER_UID" >/dev/null || useradd --uid "$VIEWER_UID" --gid "$VIEWER_GID" --no-create-home --home-dir /tmp/home --shell /usr/sbin/nologin spiderpics-viewer)
WORKDIR /app
COPY worker.py egress.py test_viewer.py /app/
RUN python -B test_viewer.py
CMD ["python","/app/worker.py"]
