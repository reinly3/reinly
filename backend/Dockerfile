# Reinly API image (task 3.2.1). Build from the repo root:
#   docker build -f backend/Dockerfile -t reinly-api backend
# The same image runs the API (default), migrations (`alembic upgrade head`) and the seed
# command (`python -m reinly_server.seed`).

ARG PYTHON_VERSION=3.12

# ---- build: compile wheels for the app and its dependencies ---------------------------
FROM python:${PYTHON_VERSION}-slim AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
WORKDIR /src
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip wheel --wheel-dir /wheels .

# ---- runtime -------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    REINLY_HTTP_HOST=0.0.0.0 \
    REINLY_HTTP_PORT=8000

# Install Debian security updates published since the base image was built
# (the CI Trivy gate fails on fixable HIGH/CRITICAL findings).
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*

RUN groupadd --system --gid 10001 reinly \
 && useradd --system --uid 10001 --gid reinly --home-dir /app --shell /usr/sbin/nologin reinly

COPY --from=build /wheels /wheels
RUN pip install --no-index --find-links=/wheels reinly-server && rm -rf /wheels

WORKDIR /app
COPY --chown=reinly:reinly alembic.ini ./
COPY --chown=reinly:reinly migrations ./migrations

# The gateway's workspace: a new named volume mounted here takes this owner, so the
# non-root gateway can write to it (compose.yaml).
RUN mkdir -p /srv/reinly/workspace && chown -R reinly:reinly /srv/reinly

USER 10001:10001
EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]

CMD ["python", "-m", "reinly_server"]
