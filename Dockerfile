FROM ghcr.io/astral-sh/uv:python3.12-alpine3.23 AS builder

WORKDIR /build

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0

RUN apk add --no-cache python3 py3-curl
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv venv --python /usr/bin/python3 --system-site-packages /app/.venv \
    && uv export --frozen --no-dev --no-hashes --no-emit-project --no-emit-package pycurl -o /tmp/requirements.txt \
    && uv pip install --python /app/.venv/bin/python --no-deps -r /tmp/requirements.txt

COPY pyproject.toml README.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --python /app/.venv/bin/python --no-deps .


FROM python:3.12-alpine3.23

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

COPY --from=builder /app/.venv /app/.venv
RUN apk add --no-cache \
        py3-curl \
        ca-certificates \
        git \
        curl \
        jq \
    && mkdir -p /app/configs /app/data

WORKDIR /app

EXPOSE 8000

CMD ["nvfeed", "serve", "-c", "/app/configs/nvfeed.toml"]
