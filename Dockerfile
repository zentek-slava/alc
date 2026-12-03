# One image, five entrypoints (see README of the slice):
#   web:       uvicorn alc.web.app:app --host 0.0.0.0 --port 8000   (default CMD)
#   poller:    python -m alc.poller
#   worker:    python -m alc.worker
#   scheduler: python -m alc.scheduler
#   migrate:   python -m alc.migrate

FROM ghcr.io/astral-sh/uv:0.13.12@sha256:9a080616fc96583cc7014041433121eec66b0e00d255a25b4d9ba81397716fbb AS uv

FROM python:3.13.18-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
# Dependencies first (cached layer), then the project itself.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.13.18-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 AS runtime
RUN groupadd --system --gid 10001 alc \
 && useradd --system --uid 10001 --gid alc --home-dir /app --shell /usr/sbin/nologin alc
WORKDIR /app
COPY --from=build --chown=root:root /app/.venv /app/.venv
# No LangSmith trace (it would hold mail text), as in the chart (alc.env in _helpers.tpl).
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LANGSMITH_TRACING_V2=false \
    LANGCHAIN_TRACING_V2=false \
    LANGSMITH_TRACING=false \
    LANGCHAIN_TRACING=false
USER 10001:10001
EXPOSE 8000
# The same command as the chart's web Deployment (alc.webCommand in
# infra/helm/alc/templates/_helpers.tpl; kept in step by tests/test_infra.py). The image
# is meant to run behind the ingress, which alone may set X-Forwarded-For.
# No access log: request lines carry query strings, which may hold personal data.
CMD ["uvicorn", "alc.web.app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*", "--no-access-log"]
