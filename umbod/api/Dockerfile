FROM --platform=$BUILDPLATFORM scratch AS frontend-source
COPY umbod/frontend/ /

FROM --platform=$BUILDPLATFORM oven/bun:1.5.0 AS frontend

WORKDIR /app
COPY --from=frontend-source package.json bun.lock ./
RUN bun install --frozen-lockfile

COPY --from=frontend-source tsconfig.json vite.config.ts vite.setup.config.ts ./
COPY --from=frontend-source src ./src
COPY --from=frontend-source static ./static
RUN bun run build

FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim AS builder

WORKDIR /workspace/umbod/api
ENV UV_PROJECT_ENVIRONMENT=/app/.venv
ARG UMBOD_RELEASE=development
ARG UMBOD_REVISION=unknown
ARG UMBOD_PACKAGE_VERSION

COPY umbod/api/pyproject.toml umbod/api/uv.lock ./
COPY packages/umbod-sdk/pyproject.toml packages/umbod-sdk/README.md /workspace/packages/umbod-sdk/
RUN uv sync --frozen --no-default-groups --no-install-local

COPY packages/umbod-sdk/src /workspace/packages/umbod-sdk/src
COPY umbod/api/README.md ./
COPY umbod/api/src ./src
COPY LICENSE /workspace/LICENSE
COPY skills/integrations/run-diagnostics/SKILL.md /workspace/skills/integrations/run-diagnostics/SKILL.md
COPY skills/integrations/create-portable-connector/SKILL.md /workspace/skills/integrations/create-portable-connector/SKILL.md
COPY --from=frontend /app/build /frontend
RUN python -c 'from pathlib import Path; import sys; Path("src/umbod/build_identity.py").write_text(f"from typing import Final\n\nUMBOD_RELEASE: Final[str] = {sys.argv[1]!r}\nUMBOD_REVISION: Final[str] = {sys.argv[2]!r}\n", encoding="utf-8")' "$UMBOD_RELEASE" "$UMBOD_REVISION"
RUN if [ -n "$UMBOD_PACKAGE_VERSION" ]; then \
        uv version --frozen "$UMBOD_PACKAGE_VERSION" && uv add --frozen "umbod-sdk==$UMBOD_PACKAGE_VERSION" || exit 1; \
    fi \
    && uv build /workspace/packages/umbod-sdk --wheel --no-sources --out-dir /wheels \
    && UMBOD_FRONTEND_BUILD_DIR=/frontend uv build --wheel --no-sources --out-dir /wheels \
    && uv pip install --python /app/.venv/bin/python --no-deps /wheels/*.whl \
    && uv pip check --python /app/.venv/bin/python \
    && /app/.venv/bin/python -c 'from umbod.hosting.frontend import validate_frontend_assets; validate_frontend_assets()'

RUN apt-get update \
    && apt-get install --no-install-recommends --yes binutils \
    && find /app/.venv -type f -name '*.so' -exec strip --strip-unneeded {} + \
    && install -d -m 0700 -o 10001 -g 10001 /standalone/data \
    && rm -rf /var/lib/apt/lists/*

FROM golang:1.27-alpine AS gosu-builder
WORKDIR /build/gosu
RUN go mod init umbod.local/gosu-builder \
    && go mod edit -require=github.com/tianon/gosu@v0.0.0-20261025094355-29b939aa5bd4 -require=golang.org/x/sys@v0.44.0 \
    && CGO_ENABLED=0 go build -mod=mod -trimpath -o /go/bin/gosu github.com/tianon/gosu

FROM python:3.14-slim AS python-runtime
RUN python -m pip uninstall --yes pip \
    && rm -rf /usr/local/lib/python3.14/ensurepip /usr/local/include /usr/local/lib/pkgconfig \
    && mkdir /runtime-libs \
    && cp -L /usr/lib/*/libsqlite3.so.0 /usr/lib/*/libffi.so.8 /runtime-libs/

FROM gcr.io/distroless/cc-debian13

WORKDIR /app

COPY --from=python-runtime /usr/local /usr/local
COPY --from=python-runtime /runtime-libs /usr/local/lib
COPY --from=builder /app/.venv /app/.venv
COPY --from=gosu-builder /go/bin/gosu /usr/local/bin/gosu
COPY --from=builder /standalone/ /

ENV PATH="/app/.venv/bin:$PATH"
ENV LD_LIBRARY_PATH="/usr/local/lib"
ENV PYTHONDONTWRITEBYTECODE=1
ENV PORT=8000

RUN ["gosu", "10001:10001", "python", "-c", "import ctypes, os, psycopg, sqlite3; assert os.getuid() == 10001 and os.access('/data', os.W_OK)"]

CMD ["gosu", "10001:10001", "umbod", "local", "serve", "--container", "--data-dir", "/data"]
