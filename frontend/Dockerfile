# =====================================================================
# kb-site frontend image (Node build -> nginx static serve, non-root)
# Build context is ../frontend -- see deploy/docker-compose.yml
#
# TWO STAGES
# ----------
# Stage 1 builds the SPA with Node. Stage 2 serves the resulting static
# files with nginx. The build toolchain (node, npm, ~300MB of
# node_modules including playwright and vitest) never reaches the runtime
# image -- only the few hundred KB of hashed assets do.
#
# The runtime stage is the STOCK nginx:alpine, not a custom base. That
# matters: this project's nginx configuration deliberately uses only
# directives shipped with the official image (no brotli, no lua, no
# third-party modules), so `nginx -t` passes on a fresh pull. Building a
# custom nginx with extra modules would break that guarantee for no
# benefit -- gzip covers the asset types this site serves.
# =====================================================================

# ---------- stage 1: build the SPA ----------
FROM node:22-alpine AS builder

WORKDIR /build

# Copy the manifests FIRST and install before copying source. Docker caches a
# layer until its inputs change, so ordering this way means a source-only edit
# reuses the cached `npm ci` layer and rebuilds in seconds. Reversing the order
# would reinstall dependencies on every commit.
#
# `npm ci` rather than `npm install`: ci deletes node_modules and installs
# exactly what package-lock.json specifies, so the build is reproducible and a
# stale or partially-installed tree cannot survive from a cached layer.
COPY package.json package-lock.json ./
RUN npm ci

# Source and build inputs. VITE_* are build-time constants baked into the
# bundle by Vite -- they are NOT available at runtime, which is why they are
# ARGs here rather than environment on the serving container. A value passed
# to the wrong one silently produces a bundle that talks to the wrong API.
COPY . .

ARG VITE_API_BASE_URL=/api/v1
ARG VITE_APP_TITLE=Flute
# v4.0.1：版本号，由一键更新执行器传入（compose 的 BUILD_SHA），用于“有新版本”提示。
ARG VITE_BUILD_SHA=dev
ENV VITE_API_BASE_URL=${VITE_API_BASE_URL} \
    VITE_APP_TITLE=${VITE_APP_TITLE} \
    VITE_BUILD_SHA=${VITE_BUILD_SHA}

# `npm run build` runs `vue-tsc --noEmit` before `vite build`, so a type error
# fails the image build rather than shipping a broken bundle. That is the point
# of doing the typecheck here rather than trusting a local run: CI and a
# developer's machine cannot disagree about what is type-correct.
#
# The heap cap is for the 2GB production server: Node sizes its default old
# space at roughly half of host memory (~890MB observed), and vue-tsc over the
# whole SPA exceeds that -- the build died with "JavaScript heap out of
# memory" (exit 134). 1536MB lets the process spill into the 2G swapfile
# instead of aborting; the server's running stack should be stopped during the
# build so physical RAM is free.
ENV NODE_OPTIONS=--max-old-space-size=1536
RUN npm run build

# ---------- stage 2: serve with nginx ----------
FROM nginx:1.27-alpine AS runtime

# nginx:alpine already defines a non-root `nginx` user (uid 101), but this
# project's convention is uid 10001 (see backend/Dockerfile). Aligning the two
# means a volume or bind mount shared between containers has one consistent
# owner, and host-side permission fixes apply the same way to both.
RUN addgroup -g 10001 appgroup \
    && adduser -u 10001 -G appgroup -D -H -S appuser \
    # The stock image's log symlinks point at /var/log/nginx/*.log, a root-owned
    # directory. This config logs to /dev/stdout and /dev/stderr instead, so
    # those paths are never opened -- but the default conf.d site is replaced
    # below and would otherwise still be read at startup.
    && rm -f /etc/nginx/conf.d/default.conf \
    && mkdir -p /usr/share/nginx/html \
    && chown -R appuser:appgroup /usr/share/nginx/html

# The built assets. COPY --from pulls only this directory out of the builder,
# which is what keeps node_modules out of the final image.
COPY --from=builder --chown=appuser:appgroup /build/dist /usr/share/nginx/html

# Configuration. Placed at /etc/nginx/nginx.conf (the main config) rather than
# conf.d/, because it declares `worker_processes` and `events{}` -- main-context
# directives that are invalid inside conf.d (which nginx includes within http{}).
#
# Path is relative to the BUILD CONTEXT, which compose sets to ../frontend --
# so this is frontend/nginx.conf on the host, not frontend/frontend/nginx.conf.
COPY nginx.conf /etc/nginx/nginx.conf

# This container listens on 8080 and runs as uid 10001; see the header of
# frontend/nginx.conf for why 80 is not used. `expose` documents the port for
# the internal network without publishing it on the host.
USER appuser
EXPOSE 8080

# wget ships with busybox in the alpine image, so no extra package is needed.
# `-qO-` fetches and discards: the healthcheck cares about reachability, not
# the body. Hitting /nginx-health rather than / means a corrupted index.html
# cannot make an unhealthy container look healthy.
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD wget -qO- http://127.0.0.1:8080/nginx-health || exit 1

# The stock image's entrypoint runs envsubst over /etc/nginx/templates and then
# starts nginx in the foreground. This config has no ${VARS} to substitute (all
# build-time values are already baked in), so the entrypoint's template step is
# a harmless no-op and nginx -g "daemon off;" is what actually runs.
CMD ["nginx", "-g", "daemon off;"]
