FROM --platform=$BUILDPLATFORM oven/bun:1.5.0 AS builder

WORKDIR /app
COPY package.json bun.lock ./
RUN bun install --frozen-lockfile

COPY tsconfig.json vite.config.ts vite.setup.config.ts ./
COPY src ./src
COPY static ./static
RUN bun run build

FROM nginx:1.30.9-trixie

RUN apt-get update \
    && apt-get install -y --no-install-recommends jq zlib1g \
    && rm -rf /var/lib/apt/lists/* \
    && rm -rf /usr/share/nginx/html/* \
    && mkdir -p /tmp/umbod \
    && chown nginx:nginx /tmp/umbod
COPY --from=builder /app/build /usr/share/nginx/html
COPY deployment/nginx.conf /etc/nginx/nginx.conf
COPY deployment/default.conf.template /etc/nginx/templates/default.conf.template
COPY deployment/start.sh /usr/local/bin/umbod-frontend
COPY deployment/generate-config.sh /usr/local/bin/generate-config.sh

USER nginx
EXPOSE 3000
ENTRYPOINT ["/bin/sh", "/usr/local/bin/umbod-frontend"]
