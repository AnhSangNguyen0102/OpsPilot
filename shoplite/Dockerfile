# One image for every ShopLite service; the command picks which app uvicorn serves.
# Build from the repo root: docker build -t shoplite:dev -f shoplite/Dockerfile .
#
# Stage 1 resolves dependencies with uv from the lock file; stage 2 copies only the
# virtualenv and the source, so the runtime image has no uv, no build cache, no dev tools.
# The runtime works with a read-only root filesystem (bytecode is compiled at build time).

FROM python:3.12-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-default-groups --group shoplite --no-install-project
COPY shoplite ./shoplite
RUN python -m compileall -q shoplite

FROM python:3.12-slim
RUN useradd --create-home --uid 10001 app
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/shoplite ./shoplite
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 10001
EXPOSE 8000
CMD ["uvicorn", "shoplite.orders.app:app", "--host", "0.0.0.0", "--port", "8000"]
