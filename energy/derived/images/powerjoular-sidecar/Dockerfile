# PowerJoular sidecar for Raspberry Pi 4 / 400 / 3B+ / 3B / 2B / Zero W (64-bit OS, no power sensor).
# Built and pushed by .github/workflows/release.yml as ghcr.io/<owner>/powerjoular-sidecar:<version> (linux/arm64);
# CI builds it for linux/amd64 to check that it compiles. Local build:
#   docker buildx build --platform linux/arm64 -t powerjoular-sidecar:dev energy/derived/images/powerjoular-sidecar
# PowerJoular (GPL-3.0) is built from source with GNAT + GPRBuild, with Joular Core and CPU Load checked out
# next to it, as its README describes; the versions are pinned to the ones PowerJoular 2.0.0 declares.
FROM debian:trixie-slim AS build
RUN apt-get update \
 && apt-get install -y --no-install-recommends gnat gprbuild git ca-certificates \
 && rm -rf /var/lib/apt/lists/*
ARG POWERJOULAR_REF=2.0.0
ARG JOULARCORE_REF=0.1.1
ARG CPULOAD_REF=0.1.0
WORKDIR /src
RUN git clone --depth 1 -b "${JOULARCORE_REF}" https://github.com/joular/joularcore \
 && git clone --depth 1 -b "${CPULOAD_REF}"    https://github.com/joular/cpuload \
 && git clone --depth 1 -b "${POWERJOULAR_REF}" https://github.com/joular/powerjoular
WORKDIR /src/powerjoular
RUN gprbuild -P powerjoular.gpr -aP../joularcore -aP../cpuload -p \
 && cp bin/powerjoular /usr/local/bin/powerjoular

# Same Debian release as the build: the binary carries the Ada runtime and libgcc, and links glibc dynamically.
FROM debian:trixie-slim
COPY --from=build /usr/local/bin/powerjoular /usr/local/bin/powerjoular
COPY --from=build /src/powerjoular/LICENSE /usr/share/doc/powerjoular/LICENSE
COPY entrypoint.sh /entrypoint.sh
RUN chmod 0555 /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
