# PowerJoular sidecar for Raspberry Pi 4 / 3 / Zero (ARM, no power sensor).
# Build (multi-arch, pushes to your registry):
#   docker buildx build --platform linux/arm64,linux/arm/v7 \
#     -t ghcr.io/<owner>/powerjoular-sidecar:2.0.0 --push .
# PowerJoular needs Joular Core and CPU Load checked out next to it (per its README).
FROM debian:bookworm-slim AS build
RUN apt-get update \
 && apt-get install -y --no-install-recommends gnat gprbuild git ca-certificates \
 && rm -rf /var/lib/apt/lists/*
ARG POWERJOULAR_REF=main
ARG JOULARCORE_REF=main
ARG CPULOAD_REF=main
WORKDIR /src
RUN git clone --depth 1 -b "${JOULARCORE_REF}" https://github.com/joular/joularcore \
 && git clone --depth 1 -b "${CPULOAD_REF}"    https://github.com/joular/cpuload \
 && git clone --depth 1 -b "${POWERJOULAR_REF}" https://github.com/joular/powerjoular
WORKDIR /src/powerjoular
RUN gprbuild -P powerjoular.gpr -aP../joularcore -aP../cpuload -p -XPJ_OS=linux -XPJ_X86=False \
 && cp "$(find . -type f -name powerjoular -perm -u+x | head -n 1)" /usr/local/bin/powerjoular

FROM debian:bookworm-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgnat-12 \
 && rm -rf /var/lib/apt/lists/*
COPY --from=build /usr/local/bin/powerjoular /usr/local/bin/powerjoular
COPY entrypoint.sh /entrypoint.sh
RUN chmod 0555 /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
