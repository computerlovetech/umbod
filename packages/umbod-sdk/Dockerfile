FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim

ARG UMBOD_RELEASE=development

ENV UMBOD_RELEASE=${UMBOD_RELEASE}
ENV UV_LINK_MODE=copy

WORKDIR /workspace

COPY packages/umbod-sdk/pyproject.toml packages/umbod-sdk/README.md /opt/umbod-connector-sdk/
COPY packages/umbod-sdk/src/umbod_sdk /opt/umbod-connector-sdk/src/umbod_sdk
RUN uv pip install --system /opt/umbod-connector-sdk

CMD ["python"]
